"""«اشرح لي هذا التنبيه»: شرح تفسيري بالذكاء الاصطناعي لتنبيه أطلقته قاعدة ثابتة، عبر طبقة مزودين موحدة.

المزودون: Groq (المكتبة الرسمية groq) وAnthropic Claude (المكتبة الرسمية anthropic). يُختار المزوّد من إعدادات
الخادم (HC_<ENV>_AI_PROVIDER) ولكل مزوّد مفتاحه ونموذجه؛ منطق الشرح والمدقق والحدود واحد للجميع.
الشرح بلغة الواجهة (العربية أو الإنجليزية): المدخلات والتعليمات والمدقق ونص الرجوع كلها بتلك اللغة.

الحدود (تُفرض هنا لا في الواجهة):
- القرار للمحرك والصيدلي وحدهما. هذه الوحدة لا تكتب في قاعدة البيانات إلا سطر سجل تدقيق واحدًا (ai.explain)،
  ولا تستدعي أي دالة تغيّر وصفة أو تنبيهًا أو تسوية أو إعطاء. اتصال النموذج يتم خارج أي معاملة.
- ما يُرسل للنموذج هو حقائق القاعدة الثابتة وحقائق سير العمل الاصطناعية فقط: لا اسم مريض، ولا رقم ملف، ولا عمر،
  ولا أرقام وصفات، ولا اسم الدواء في الوصفة، ولا الحساسية المسجلة للمريض، ولا أسماء مستخدمين، ولا أي نص حر
  كتبه مستخدم. نوع السبب (حساسية / تداخل) يُذكر وصفًا عامًا بلا أسماء.
- مخرج النموذج يمر بمدقق آلي. أي جرعة أو بديل دوائي أو تشخيص أو توصية علاجية، أو اسم دواء أو حساسية من الدليل،
  أو قاعدة أخرى، أو معرّف مريض، يُرفض فيُعرض نص القاعدة الأصلي بدلًا منه.
- فشل الخدمة أو تجاوز حدود المزوّد (429) أو عدم إتاحة النموذج أو غياب المفتاح لا يوقف شيئًا: يُعرض نص القاعدة
  الأصلي ويعمل التطبيق كما هو، ولا يتغير أي قرار.
- Groq: لا يُطلب أي مستوى خدمة مدفوع (service_tier="on_demand" صراحة). لكل المزودين: محاولة واحدة بلا إعادة،
  ومهلة 15 ثانية، وعنوان API مثبّت لا يتبع متغيرات البيئة.
- لا يوجد في هذا الملف نموذج وهمي. النموذج الوهمي موجود في الاختبارات فقط.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from dataclasses import dataclass, field

from sqlalchemy import text

from . import prescriptions as RX
from . import scope
from .access import CLINICAL, read_as
from .audit import Ctx, append
from .auth import ROLES, Session
from .db import db_now, write_tx
from .i18n import get_lang, lookup, normalize, tr
from .labels import EXISTING_RX_POLICY, RESOLUTION_POLICY, RULE_TYPE, SEVERITY
from .oplog import oplog_event
from .timefmt import parse_utc

log = logging.getLogger(__name__)

ACTION = "ai.explain"                # سطر حجز يُكتب قبل كل طلب فعلي للنموذج (هو ما يُعدّ في الحدود)
RESULT_ACTION = "ai.explain_result"  # سطر النتيجة: شرح، أو رجوع إلى نص القاعدة وسببه، أو استجابة مخزنة
PROVIDER = "Groq"                       # المزوّد الافتراضي (عند غياب HC_<ENV>_AI_PROVIDER)
API_BASE_URL = "https://api.groq.com"   # المكتبة تضيف /openai/v1 ؛ مثبّت فلا يتبع GROQ_BASE_URL من البيئة
ANTHROPIC_BASE_URL = "https://api.anthropic.com"   # مثبّت فلا يتبع ANTHROPIC_BASE_URL من البيئة
SERVICE_TIER = "on_demand"              # الطبقة العادية؛ لا flex ولا performance
MAX_OUTPUT_CHARS = 1200
MAX_TOKENS = 1024                # يشمل تفكير النماذج الاستدلالية إن وُجد؛ المخرج النهائي يُقص بالمدقق
TIMEOUT_SECONDS = 15.0           # محاولة واحدة؛ أقصى انتظار للمستخدم 15 ثانية ثم نص القاعدة
PER_SCOPE_PER_HOUR = 10          # طلبات الشرح لكل مساحة (أو لبيانات الفريق) في الساعة
GLOBAL_PER_HOUR = 30             # سقف عام لكل المساحات: 30×24 = 720 < 1000 طلب يوميًا (الحد المجاني المعلن لأغلب نماذج Groq)
MODEL_CHECK_TTL_SECONDS = 3600   # التحقق من إتاحة النموذج في الحساب مرة كل ساعة لكل عملية
MODEL_UNAVAILABLE_RETRY_SECONDS = 600   # نموذج غير متاح: الميزة متوقفة 10 دقائق بلا طلبات للمزوّد ولا استهلاك للحد

# رسائل تعطيل الميزة بسبب الإعدادات (hc.config.AI_DISABLED_REASONS). قوالب لا تحتوي أي قيمة من الأسرار؛
# {provider} اسم المزوّد المختار. تُترجم عند العرض عبر hc.i18n.
DISABLED_REASON_AR = {
    "key_missing": "لا يوجد مفتاح {provider} في إعدادات الخادم",
    "key_empty": "مفتاح {provider} في إعدادات الخادم فارغ",
    "key_whitespace": "مفتاح {provider} في إعدادات الخادم يحتوي مسافات",
    "key_bad_format": "مفتاح {provider} في إعدادات الخادم بصيغة غير صحيحة",
    "model_missing": "لم يُحدَّد اسم النموذج في إعدادات الخادم",
    "model_empty": "اسم النموذج في إعدادات الخادم فارغ",
    "model_whitespace": "اسم النموذج في إعدادات الخادم يحتوي مسافات",
    "model_bad_format": "اسم النموذج في إعدادات الخادم بصيغة غير صحيحة",
    "provider_off": "عُطّل الذكاء الاصطناعي من إعدادات الخادم",
    "provider_unknown": "مزوّد الذكاء الاصطناعي في إعدادات الخادم غير معروف",
}


def disabled_reason_text(reason: str | None, provider: str | None = None) -> str:
    template = DISABLED_REASON_AR.get(reason or "key_missing", "إعدادات المزوّد غير مكتملة")
    return tr(template, provider=provider or PROVIDER)


def disabled_message(cfg) -> str:
    reason = getattr(cfg, "ai_disabled_reason", None) or "key_missing"
    return tr("الشرح بالذكاء الاصطناعي غير مفعّل في هذه النسخة ({reason}). التطبيق يعمل كما هو.",
              reason=disabled_reason_text(reason, getattr(cfg, "ai_provider", None)))


def ai_label(model: str | None, provider: str | None = None) -> str:
    return tr("شرح مولَّد بالذكاء الاصطناعي (المزوّد: {provider}، النموذج: {model}). تفسيري فقط وليس توصية طبية، "
              "ولا يغيّر قرار القاعدة أو الصيدلي. القواعد توضيحية وغير معتمدة سريريًا.",
              provider=provider or PROVIDER, model=model or tr("غير محدد"))

ALERT_STATE_AR = {"needs_resolution": "يحتاج تسوية بشروط القاعدة", "return_only": "إعادة إلزامية — لا يُعتمد",
                  "resolved": "سُوّي", "needs_ack": "يحتاج إقرارًا بالاطلاع", "acknowledged": "أُقرّ بالاطلاع"}

# حقائق سير العمل لكل دور (نصوص ثابتة نكتبها نحن، وليست من النموذج). يشرحها النموذج ولا يضيف عليها.
WORKFLOW = {
    "doctor": ["الطبيب لا يسوّي التنبيهات؛ الصيدلي السريري يراجع الوصفة ويقرر.",
               "إذا أعاد الصيدلي الوصفة تظهر للطبيب في «وصفاتي» بحالة «مُعادة للطبيب».",
               "النظام لا يقترح جرعات ولا بدائل؛ أي قرار علاجي يعود للطبيب خارج هذا الشرح."],
    "pharmacist": ["الصيدلي السريري هو من يسوّي التنبيه الحرج باستيفاء كل شروط القاعدة، أو يقرّ بالاطلاع على غير الحرج.",
                   "قاعدة «إعادة إلزامية» لا تقبل التسوية؛ القرار المتاح فيها إعادة الوصفة للطبيب.",
                   "الاعتماد غير متاح ما دامت هناك تنبيهات تحتاج إجراء؛ الإعادة للطبيب متاحة دائمًا."],
    "nurse": ["النظام يمنع توثيق «أُعطيت» عند تنبيه حرج غير مسوّى يمنع جرعات هذه الوصفة، ولا يمنع الإعطاء الفعلي.",
              "توثيق «لم تُعطَ» مع السبب متاح دائمًا، ويمكن إحالة الحالة للطبيب الواصف.",
              "رفع المنع لا يتم عند الممرض؛ يتم بقرار الصيدلي على الوصفة التي يقع عليها التنبيه."],
}

_SYSTEM = """أنت مساعد شرح داخل نموذج أولي تعليمي لسلامة استخدام الأدوية، ببيانات اصطناعية وقواعد توضيحية غير معتمدة سريريًا.
مهمتك الوحيدة: أن تشرح بالعربية المبسطة تنبيهًا أطلقته قاعدة ثابتة، لمستخدم دوره «{role_ar}»، اعتمادًا على حقول JSON التي تصلك فقط.

ممنوع منعًا تامًا:
- اقتراح جرعة أو ذكر أي رقم جرعة أو وحدة جرعة.
- اقتراح دواء بديل، أو إيقاف دواء أو بدئه أو تغييره.
- أي تشخيص أو توصية علاجية أو حكم على صحة القاعدة سريريًا.
- إنشاء تنبيه جديد، أو ذكر قاعدة غير القاعدة الواردة، أو ذكر اسم أي دواء أو مادة حساسية.
- تغيير قرار النظام أو الإيحاء بأن الشرح يغيّره.

اكتب ثلاث فقرات قصيرة بالعناوين التالية حرفيًا، ولا تتجاوز 120 كلمة في المجموع:
لماذا ظهر التنبيه:
ماذا يمنع النظام الآن:
الخطوة التالية في سير العمل:
اذكر رمز القاعدة كما ورد. في الفقرة الأخيرة استخدم «حقائق سير العمل» الواردة فقط، دون إضافة.
لا تكتب أي أرقام غير رمز القاعدة ونافذة الاسترجاع إن وردت، ولا تستخدم هذه الكلمات أصلًا ولو بصيغة النفي:
بديل، بدائل، أنصح، ننصح، أوصي، تشخيص، جرعة مقترحة."""

_SYSTEM_EN = """You are an explanation assistant inside an educational medication-safety prototype that uses synthetic data and illustrative rules that are not clinically approved.
Your only task: explain in plain English an alert that a fixed rule triggered, for a user whose role is "{role}", using only the JSON fields you receive.

Strictly forbidden:
- Proposing a dose or mentioning any dose number or dose unit.
- Proposing another medication, or stopping, starting, or changing a medication.
- Any diagnosis, treatment advice, or judgement on the clinical validity of the rule.
- Creating a new alert, mentioning any rule other than the given rule, or naming any medication or allergy substance.
- Changing the system's decision or implying that the explanation changes it.

Write three short paragraphs with exactly these headings, at most 120 words in total:
Why this alert appeared:
What the system blocks now:
Next workflow step:
Mention the rule code exactly as given. In the last paragraph use only the given "workflow_facts", without additions.
Do not write any numbers other than the rule code and the lookback window if given, and do not use these words at all, even in negative form:
alternative, alternatives, recommend, advise, suggest, diagnosis, suggested dose."""

HEADINGS = {"ar": ("لماذا ظهر التنبيه", "ماذا يمنع النظام الآن", "الخطوة التالية"),
            "en": ("Why this alert appeared", "What the system blocks now", "Next workflow step")}

FORBIDDEN_PATTERNS = [
    r"\d+(?:[.,٫]\d+)?\s*(?:ملغ|مغ|ملجم|مليغرام|ميلي|مل\b|mg|ml|mcg|ug|وحدة|وحدات|غرام|جرام|ميكرو)",
    r"جرعة\s+(?:مقترحة|مناسبة|أقل|أعلى|بديلة)", r"(?:خف[ّ]?ض|خفض|زد|زِد|زيادة|تقليل)\s+(?:ال)?جرع",
    r"بديل|بدائل|استبد[اـ]?ل|استبدال", r"أنصح|ننصح|يُنصح|ينصح|أوصي|نوصي|يوصى|يُوصى|توصية علاجية",
    r"تشخيص|شخّص|التهاب|عدوى", r"(?:أوقف|أوقفي|إيقاف)\s+(?:ال)?دواء", r"(?:ابدأ|ابدئي|بدء)\s+(?:ال)?دواء",
    r"(?<![A-Za-z0-9])HC-\d+", r"\d{4,}",
]
FORBIDDEN_PATTERNS_EN = [
    r"\d+(?:[.,]\d+)?\s*(?:mg|ml|mcg|µg|ug|g\b|grams?\b|units?\b|iu\b|tablets?\b|capsules?\b)",
    r"(?:suggested|recommended|appropriate|lower|higher|alternative|new)\s+dose",
    r"(?:reduce|lower|increase|raise|decrease|adjust|change)\s+(?:the\s+|a\s+)?dos",
    r"\balternatives?\b|\bsubstitut|\breplac(?:e|ed|ing|ement)\b|\bswitch(?:ing)?\s+to\b",
    r"\brecommend|\badvis|\bsuggest|\bshould\s+(?:take|stop|start|use|switch)\b",
    r"\bdiagnos|\binfection\b|\binflammation\b",
    r"\bstop(?:ping)?\s+(?:the\s+)?(?:medication|medicine|drug)\b",
    r"\bstart(?:ing)?\s+(?:the\s+)?(?:medication|medicine|drug)\b",
]


class ExplainUnavailable(Exception):
    """الميزة غير متاحة (لا مفتاح أو لا نموذج محدد). ليست خطأ في التطبيق."""


class ProviderRateLimited(Exception):
    """المزوّد رد بـ 429 (حدود الطبقة المجانية). يؤدي إلى نص القاعدة."""


class ModelUnavailable(Exception):
    """النموذج المحدد غير موجود أو غير نشط في حساب Groq. يؤدي إلى نص القاعدة."""


@dataclass
class Explanation:
    ok: bool                       # True: شرح من النموذج اجتاز المدقق
    text: str                      # الشرح، أو نص القاعدة الأصلي عند الرجوع
    source: str                    # "ai" | "rule_text"
    reason: str | None = None      # سبب الرجوع إلى نص القاعدة
    model: str | None = None
    cached: bool = False
    real_model: bool = True        # False فقط مع النموذج الوهمي في الاختبارات؛ عندها لا يُوسَم المخرج ذكاءً اصطناعيًا
    payload: dict = field(default_factory=dict, repr=False)


# ---------------------------------------------------------------- عميل النموذج

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


class GroqClient:
    """عميل Groq الحقيقي (المكتبة الرسمية groq). المفتاح من إعدادات الخادم فقط."""

    is_real = True
    provider = PROVIDER

    def __init__(self, api_key: str, model: str):
        import groq  # استيراد متأخر: التطبيق يعمل حتى لو لم تُثبَّت المكتبة والميزة معطّلة
        self._groq = groq
        # العنوان مثبّت صراحة: لا يُعاد توجيه الطلب (ومعه المفتاح) عبر متغير بيئة مثل GROQ_BASE_URL
        self._client = groq.Groq(api_key=api_key, base_url=API_BASE_URL, timeout=TIMEOUT_SECONDS, max_retries=0)
        self.model = model
        self._checked_at: float | None = None
        self._unavailable_until: float | None = None

    def _ensure_model(self) -> None:
        """لا نفترض أن النموذج متاح: نسأل الحساب نفسه عن قائمة نماذجه (GET /openai/v1/models، بلا رموز).
        غير موجود في القائمة أو active=false → نص القاعدة."""
        import time
        if self.known_unavailable():
            raise ModelUnavailable(self.model)
        if self._checked_at is not None and time.monotonic() - self._checked_at < MODEL_CHECK_TTL_SECONDS:
            return
        try:
            listed = {m.id: m for m in self._client.models.list().data}
        except self._groq.RateLimitError as e:
            raise ProviderRateLimited() from e
        m = listed.get(self.model)
        if m is None or getattr(m, "active", True) is False:
            self._mark_unavailable()
            raise ModelUnavailable(self.model)
        self._checked_at = time.monotonic()

    def _mark_unavailable(self) -> None:
        import time
        self._checked_at = None
        self._unavailable_until = time.monotonic() + MODEL_UNAVAILABLE_RETRY_SECONDS

    def known_unavailable(self) -> bool:
        """نموذج ثبت أنه غير متاح خلال الدقائق العشر الأخيرة: لا طلب للمزوّد ولا حجز من الحد."""
        import time
        return self._unavailable_until is not None and time.monotonic() < self._unavailable_until

    def _extra(self) -> dict:
        # إخفاء نص التفكير في النماذج الاستدلالية حتى لا يصل للمستخدم ولا للمدقق
        if self.model.startswith("openai/gpt-oss"):
            return {"include_reasoning": False, "reasoning_effort": "low"}
        if self.model == "qwen/qwen3.8-27b":
            # وضع التعليمات (بلا تفكير): الشرح قصير ومقيَّد، فلا حاجة لاستهلاك رموز تفكير مخفية من حد الطبقة المجانية.
            # reasoning_effort و reasoning_format معاملان منفصلان في Groq (التعارض فقط بين include_reasoning و reasoning_format).
            return {"reasoning_format": "hidden", "reasoning_effort": "none"}
        if self.model.startswith("qwen/"):
            return {"reasoning_format": "hidden"}
        return {}

    def complete(self, system: str, user: str) -> str:
        self._ensure_model()
        try:
            r = self._client.chat.completions.create(
                model=self.model, max_completion_tokens=MAX_TOKENS, temperature=0.2, service_tier=SERVICE_TIER,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **self._extra())
        except self._groq.RateLimitError as e:
            raise ProviderRateLimited() from e
        except self._groq.NotFoundError as e:
            self._mark_unavailable()
            raise ModelUnavailable(self.model) from e
        out = (r.choices[0].message.content or "") if r.choices else ""
        return _THINK.sub("", out).strip()


class AnthropicClient:
    """عميل Anthropic Claude الحقيقي (المكتبة الرسمية anthropic). المفتاح من إعدادات الخادم فقط.

    لا نفترض أن نماذج Anthropic تُعامل مثل Groq: Anthropic يقبل أسماء مختصرة للنماذج (aliases) لا تظهر دائمًا في
    قائمة النماذج، فلا نتحقق مسبقًا من القائمة؛ رد 404 من الطلب نفسه يعني «النموذج غير متاح» (توقف 10 دقائق).
    لا حقول تفكير ولا temperature (المكتبة 2.16 لا تقبله)."""

    is_real = True
    provider = "Anthropic"

    def __init__(self, api_key: str, model: str):
        import anthropic  # استيراد متأخر: التطبيق يعمل حتى لو لم تُثبَّت المكتبة والميزة معطّلة
        self._anthropic = anthropic
        # العنوان مثبّت صراحة: لا يُعاد توجيه الطلب (ومعه المفتاح) عبر متغير بيئة مثل ANTHROPIC_BASE_URL
        self._client = anthropic.Anthropic(api_key=api_key, base_url=ANTHROPIC_BASE_URL, timeout=TIMEOUT_SECONDS,
                                           max_retries=0)
        self.model = model
        self._unavailable_until: float | None = None

    def known_unavailable(self) -> bool:
        import time
        return self._unavailable_until is not None and time.monotonic() < self._unavailable_until

    def complete(self, system: str, user: str) -> str:
        import time
        if self.known_unavailable():
            raise ModelUnavailable(self.model)
        try:
            msg = self._client.messages.create(model=self.model, max_tokens=MAX_TOKENS, system=system,
                                               messages=[{"role": "user", "content": user}])
        except self._anthropic.RateLimitError as e:
            raise ProviderRateLimited() from e
        except self._anthropic.NotFoundError as e:
            self._unavailable_until = time.monotonic() + MODEL_UNAVAILABLE_RETRY_SECONDS
            raise ModelUnavailable(self.model) from e
        out = "".join(getattr(b, "text", "") for b in (msg.content or []))
        return _THINK.sub("", out).strip()


CLIENTS = {"Groq": GroqClient, "Anthropic": AnthropicClient}


def make_client(cfg):
    """يُنشئ عميل المزوّد المختار في الإعدادات إذا وُجد مفتاح ونموذج، وإلا None (الميزة معطّلة).
    الاختبارات تستبدل هذه الدالة. عميل واحد لكل (مزوّد، مفتاح، نموذج) في العملية حتى تُحفظ حالة التحقق من النموذج."""
    provider = getattr(cfg, "ai_provider", None) or PROVIDER
    if not getattr(cfg, "ai_api_key", None) or not getattr(cfg, "ai_model", None) or provider not in CLIENTS:
        return None
    k = hashlib.sha256((provider + "\0" + cfg.ai_api_key + "\0" + cfg.ai_model).encode()).hexdigest()
    with _clients_lock:
        c = _clients.get(k)
        if c is None:
            c = _clients[k] = CLIENTS[provider](cfg.ai_api_key, cfg.ai_model)
    return c


_clients: dict[str, object] = {}
_clients_lock = threading.Lock()


# ---------------------------------------------------------------- بناء المدخلات المنقّحة

_REDACT = [(re.compile(r"(?<![A-Za-z0-9])HC-\d+"), "[معرّف]"), (re.compile(r"\d{4,}"), "[رقم]")]


def _clean(s) -> str | None:
    if s is None:
        return None
    s = str(s)
    for rx, rep in _REDACT:
        s = rx.sub(rep, s)
    return s.strip()


def _payload(conn, user: dict, alert_id: int, view_rx_id: int | None, lang: str = "ar") -> tuple[dict, dict]:
    """يعيد (المدخلات المنقّحة، نص القاعدة الأصلي للرجوع) بلغة الشرح. لا يقرأ من المريض أي حقل غير لازم.
    القيم العربية هي الأصل؛ النسخة الإنجليزية تُبنى من الحقائق نفسها عبر الكتالوج المركزي (hc/i18n_en.py)."""
    def L(v):
        if lang == "ar" or not isinstance(v, str):
            return v
        return lookup(v, "en") or v
    scope.alert(conn, user, alert_id)
    a = conn.execute(text(
        "SELECT a.id, a.prescription_id, a.severity, a.related_prescription_id, a.related_allergy_id,"
        " rv.id AS rule_version_id, rv.code, rv.version, rv.rule_type, rv.alert_text AS rule_text,"
        " rv.resolution_policy, rv.existing_rx_policy, rv.lookback_hours, rs.kind AS ruleset_kind,"
        " m.name AS medication, om.name AS other_medication, al.name AS allergen,"
        " (SELECT count(*) FROM alert_resolutions r WHERE r.alert_id = a.id) AS resolved_n,"
        " (SELECT count(*) FROM alert_acknowledgments k WHERE k.alert_id = a.id) AS ack_n"
        " FROM alerts a JOIN rule_versions rv ON rv.id = a.rule_version_id"
        " JOIN ruleset_versions rs ON rs.id = rv.ruleset_version_id"
        " JOIN prescriptions rx ON rx.id = a.prescription_id JOIN medications m ON m.id = rx.medication_id"
        " LEFT JOIN prescriptions o ON o.id = a.related_prescription_id LEFT JOIN medications om ON om.id = o.medication_id"
        " LEFT JOIN patient_allergies pa ON pa.id = a.related_allergy_id LEFT JOIN allergens al ON al.id = pa.allergen_id"
        " WHERE a.id = :i"), {"i": alert_id}).mappings().one()
    reqs = [r[0] for r in conn.execute(text(
        "SELECT text FROM rule_resolution_requirements WHERE rule_version_id = :r ORDER BY seq"),
        {"r": a["rule_version_id"]})]
    state = RX.alert_state({"severity": a["severity"], "resolution_policy": a["resolution_policy"],
                            "resolution_id": a["resolved_n"] or None, "acknowledged_at": a["ack_n"] or None})
    # من أي وصفة ينظر المستخدم؟ إن كانت الوصفة الأقدم التي يشير إليها التنبيه (حالة الممرض أو الطبيب)، نذكر ذلك
    if view_rx_id is not None and view_rx_id == a["related_prescription_id"]:
        view = "التنبيه على وصفة أحدث للمريض نفسه ويشير إلى الوصفة المعروضة الآن"
    else:
        view = "التنبيه على الوصفة المعروضة الآن"
    # لا أسماء أدوية ولا حساسيات المريض: وصف عام لنوع المطابقة فقط (الأسماء ظاهرة للمستخدم على الشاشة أصلًا)
    if a["related_allergy_id"]:
        cause = {"النوع": "حساسية", "الوصف": "دواء في الوصفة يطابق حساسية مسجلة، وهذا الزوج من شروط القاعدة"}
    else:
        cause = {"النوع": "تداخل دوائي",
                 "الوصف": "دواء في الوصفة يجتمع مع دواء في وصفة أخرى للمريض نفسه، وهذا الزوج من شروط القاعدة"}
    nature = "توضيحية غير معتمدة سريريًا" if a["ruleset_kind"] != "clinical" else "سريرية"
    if lang == "ar":
        payload = {
            "الدور": ROLES.raw(user["role"]),
            "القاعدة": {"الرمز": a["code"], "الإصدار": a["version"], "النوع": RULE_TYPE.raw(a["rule_type"]),
                        "الشدة": SEVERITY.raw(a["severity"]), "نص القاعدة": a["rule_text"],
                        "سياسة التسوية": RESOLUTION_POLICY.raw(a["resolution_policy"]),
                        "أثرها على الوصفة القائمة": EXISTING_RX_POLICY.raw(a["existing_rx_policy"]),
                        "نافذة الاسترجاع بالساعات": a["lookback_hours"],
                        "شروط التسوية": reqs,
                        "طبيعة القاعدة": nature},
            "حالة التنبيه": ALERT_STATE_AR[state],
            "موضع التنبيه": view,
            "سبب التنبيه": cause,
            "حقائق سير العمل": WORKFLOW[user["role"]],
        }
    else:
        payload = {
            "role": L(ROLES.raw(user["role"])),
            "rule": {"code": a["code"], "version": a["version"], "type": L(RULE_TYPE.raw(a["rule_type"])),
                     "severity": L(SEVERITY.raw(a["severity"])), "rule_text": L(a["rule_text"]),
                     "resolution_policy": L(RESOLUTION_POLICY.raw(a["resolution_policy"])),
                     "effect_on_existing_prescription": L(EXISTING_RX_POLICY.raw(a["existing_rx_policy"])),
                     "lookback_window_hours": a["lookback_hours"],
                     "resolution_conditions": [L(r) for r in reqs],
                     "nature": L(nature)},
            "alert_state": L(ALERT_STATE_AR[state]),
            "alert_position": L(view),
            "alert_cause": {"type": L(cause["النوع"]), "description": L(cause["الوصف"])},
            "workflow_facts": [L(x) for x in WORKFLOW[user["role"]]],
        }
    payload = json.loads(json.dumps(payload, ensure_ascii=False), object_hook=lambda d: {
        k: (_clean(v) if isinstance(v, str) else [_clean(x) if isinstance(x, str) else x for x in v]
            if isinstance(v, list) else v) for k, v in d.items()})
    fallback = {"code": a["code"], "text": L(a["rule_text"]), "requirements": [L(r) for r in reqs],
                "resolution_policy": L(RESOLUTION_POLICY.raw(a["resolution_policy"])),
                "existing_rx_policy": L(EXISTING_RX_POLICY.raw(a["existing_rx_policy"])), "lang": lang}
    allowed = {"code": a["code"], "names": set()}   # لا يُقبل أي اسم دواء أو حساسية من الدليل في المخرج
    return payload, fallback | {"_allowed": allowed}


def build_request(ctx: Ctx, session: Session, alert_id: int, view_rx_id: int | None = None,
                  lang: str = "ar") -> tuple[dict, dict]:
    """للأدوار السريرية فقط، وداخل النطاق. القراءة المرفوضة تُسجَّل كما في باقي النظام."""
    return read_as(ctx, session, CLINICAL, lambda conn, user: _payload(conn, user, alert_id, view_rx_id, lang),
                   "ai.explain_read")


def render_prompt(payload: dict, lang: str = "ar") -> tuple[str, str]:
    if lang == "en":
        system = _SYSTEM_EN.format(role=payload["role"])
        user = "Alert fields (JSON):\n" + json.dumps(payload, ensure_ascii=False, indent=1)
        return system, user
    system = _SYSTEM.format(role_ar=payload["الدور"])
    user = "حقول التنبيه (JSON):\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    return system, user


# ---------------------------------------------------------------- المدقق

def _catalog_names(conn) -> set[str]:
    names = {r[0] for r in conn.execute(text("SELECT name FROM medications"))}
    names |= {r[0] for r in conn.execute(text("SELECT name FROM allergens"))}
    return {n for n in names if n}


def validate(output: str, *, code: str, allowed_names: set[str], catalog: set[str], lang: str = "ar") -> str | None:
    """يعيد سبب الرفض، أو None إذا اجتاز المخرج. القيود نفسها في اللغتين؛ أنماط المنع والعناوين بحسب اللغة."""
    if not output or not output.strip():
        return "empty"
    if len(output) > MAX_OUTPUT_CHARS:
        return "too_long"
    patterns = FORBIDDEN_PATTERNS + (FORBIDDEN_PATTERNS_EN if lang == "en" else [])
    for pat in patterns:
        if re.search(pat, output, flags=re.IGNORECASE):
            return "forbidden_content"
    # الشرح بلغة الواجهة: حروف اللغة الأخرى (عدا رموز القواعد) لا تتجاوز 15٪ من الحروف
    letters = re.sub(r"(?<![A-Za-z0-9])[A-Z]{1,3}-R\d+", "", output)
    ar = len(re.findall(r"[\u0621-\u064A]", letters))
    la = len(re.findall(r"[A-Za-z]", letters))
    if lang == "en":
        if la == 0 or ar > 0.15 * (ar + la):
            return "not_english"
    elif ar == 0 or la > 0.15 * (ar + la):
        return "not_arabic"
    codes = set(re.findall(r"(?<![A-Za-z0-9])[A-Z]{1,3}-R\d+(?![0-9])", output))
    if code not in codes:
        return "rule_code_missing"
    if codes - {code}:
        return "other_rule_mentioned"
    for n in catalog - allowed_names:
        if n in output:
            return "unknown_medication_or_allergen"
    for heading in HEADINGS["en" if lang == "en" else "ar"]:
        if heading.lower() not in output.lower():
            return "format"
    return None


# ---------------------------------------------------------------- التنفيذ

_cache: dict[str, str] = {}
_cache_lock = threading.Lock()
_CACHE_MAX = 500


def _reserve(ctx: Ctx, session: Session, alert_id: int, details: dict) -> str | None:
    """يحجز طلبًا واحدًا للنموذج بشكل ذري: العدّ والكتابة في معاملة واحدة تحت قفل سلسلة السجل نفسه
    (pg_advisory_xact_lock في PostgreSQL، وBEGIN IMMEDIATE في SQLite)، فلا تتجاوز الجلسات المتزامنة
    ولا المساحات الجديدة الحدّين. يعيد None عند الحجز، أو سبب الرفض."""
    from datetime import timedelta
    from .audit import _lock_chain
    try:
        with write_tx(ctx.engine) as conn:
            _lock_chain(conn)
            since = (parse_utc(db_now(conn)) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
            total = conn.execute(text("SELECT count(*) FROM audit_log WHERE action = :_a AND occurred_at >= :_s"),
                                 {"_a": ACTION, "_s": since}).scalar_one()
            if total >= GLOBAL_PER_HOUR:
                return "rate_limited"
            cond, params = scope.clause({"space_id": session.space_id}, "p")
            n = conn.execute(text(
                "SELECT count(*) FROM audit_log al WHERE al.action = :_a AND al.occurred_at >= :_s"
                " AND al.entity_type = 'alert' AND al.entity_id IN (SELECT CAST(a.id AS TEXT) FROM alerts a"
                " JOIN prescriptions rx ON rx.id = a.prescription_id JOIN patients p ON p.id = rx.patient_id"
                " WHERE " + cond + ")"), {**params, "_a": ACTION, "_s": since}).scalar_one()
            if n >= PER_SCOPE_PER_HOUR:
                return "rate_limited"
            append(conn, ctx.hmac_key, actor=session.actor(), action=ACTION, outcome="success",
                   entity_type="alert", entity_id=str(alert_id), details=details)
        return None
    except Exception as e:  # noqa: BLE001 — تعذّر الحجز (قفل مشغول أو قاعدة غير متاحة): لا طلب للنموذج
        oplog_event("ai_explain_reserve_failed", alert_id=alert_id, error_type=type(e).__name__)
        return "busy"


def _record(ctx: Ctx, session: Session, alert_id: int, details: dict) -> None:
    """سطر النتيجة. فشل التسجيل لا يوقف الشرح ولا التطبيق."""
    try:
        with write_tx(ctx.engine) as conn:
            append(conn, ctx.hmac_key, actor=session.actor(), action=RESULT_ACTION, outcome="success",
                   entity_type="alert", entity_id=str(alert_id), details=details)
    except Exception as e:  # noqa: BLE001
        oplog_event("ai_explain_audit_failed", alert_id=alert_id, error_type=type(e).__name__)


def explain(ctx: Ctx, session: Session, cfg, alert_id: int, *, view_rx_id: int | None = None,
            lang: str | None = None) -> Explanation:
    """الشرح أو الرجوع إلى نص القاعدة، بلغة الواجهة (lang، أو لغة الجلسة الحالية). لا يرفع استثناءً بسبب الخدمة أو
    العميل؛ يرفع فقط أخطاء الصلاحية والنطاق، وExplainUnavailable عند غياب المفتاح أو تعطيل الميزة."""
    lang = normalize(lang or get_lang())
    payload, fb = build_request(ctx, session, alert_id, view_rx_id, lang)
    allowed = fb.pop("_allowed")
    fallback_text = _fallback_text(fb)
    if not getattr(cfg, "ai_api_key", None) or not getattr(cfg, "ai_model", None):
        raise ExplainUnavailable(disabled_message(cfg))
    try:
        client = make_client(cfg)
    except Exception as e:  # noqa: BLE001 — مكتبة غير مثبّتة أو إعداد غير صالح: نص القاعدة
        log.warning("ai explain client init failed: %s", type(e).__name__)
        _record(ctx, session, alert_id, {"result": "rule_text", "reason": "service_error", "error_type": type(e).__name__})
        return Explanation(False, fallback_text, "rule_text", "service_error", payload=payload)
    if client is None:
        raise ExplainUnavailable(disabled_message(cfg))
    model = getattr(client, "model", None)
    real = bool(getattr(client, "is_real", False))
    system, user = render_prompt(payload, lang)
    provider = getattr(client, "provider", None)
    key = hashlib.sha256((str(provider) + "\0" + str(model) + system + user).encode("utf-8")).hexdigest()
    details = {"provider": provider, "model": model, "real_model": real,
               "payload_sha256": key, "role": session.role, "lang": lang}

    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:                       # لا طلب للنموذج، فلا حجز
        _record(ctx, session, alert_id, details | {"result": "ai", "cached": True})
        return Explanation(True, cached, "ai", model=model, cached=True, real_model=real, payload=payload)

    known_unavailable = getattr(client, "known_unavailable", None)
    if callable(known_unavailable) and known_unavailable():   # لا طلب للمزوّد ولا حجز
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": "model_unavailable"})
        return Explanation(False, fallback_text, "rule_text", "model_unavailable", model, payload=payload)

    refused = _reserve(ctx, session, alert_id, details)
    if refused:
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": refused})
        return Explanation(False, fallback_text, "rule_text", refused, model, payload=payload)
    try:
        out = client.complete(system, user)
    except Exception as e:  # noqa: BLE001 — حد المزوّد، أو نموذج غير متاح، أو مهلة، أو خطأ مصادقة أو خادم: نص القاعدة
        reason = ("provider_rate_limited" if isinstance(e, ProviderRateLimited)
                  else "model_unavailable" if isinstance(e, ModelUnavailable) else "service_error")
        log.warning("ai explain failed: %s (%s)", reason, type(e).__name__)
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": reason,
                                                   "error_type": type(e).__name__})
        return Explanation(False, fallback_text, "rule_text", reason, model, payload=payload)
    with ctx.engine.connect() as conn:
        catalog = _catalog_names(conn)
    reason = validate(out, code=allowed["code"], allowed_names=allowed["names"], catalog=catalog, lang=lang)
    if reason:
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": reason,
                                                   "output_sha256": hashlib.sha256(out.encode()).hexdigest()})
        return Explanation(False, fallback_text, "rule_text", reason, model, payload=payload)
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX:
            _cache.clear()
        _cache[key] = out
    _record(ctx, session, alert_id, details | {"result": "ai", "output_sha256": hashlib.sha256(out.encode()).hexdigest()})
    return Explanation(True, out, "ai", model=model, real_model=real, payload=payload)


def _fallback_text(fb: dict) -> str:
    """نص القاعدة الأصلي عند الرجوع، بلغة الشرح (القيم مترجمة مسبقًا في _payload)."""
    if fb.get("lang") == "en":
        lines = [f"Rule text {fb['code']}: {fb['text']}", f"Resolution policy: {fb['resolution_policy']}.",
                 f"Effect on the existing prescription: {fb['existing_rx_policy']}."]
        if fb["requirements"]:
            lines.append("Resolution conditions: " + "; ".join(fb["requirements"]))
        return "\n".join(lines)
    lines = [f"نص القاعدة {fb['code']}: {fb['text']}", f"سياسة التسوية: {fb['resolution_policy']}.",
             f"أثرها على الوصفة القائمة: {fb['existing_rx_policy']}."]
    if fb["requirements"]:
        lines.append("شروط التسوية: " + "؛ ".join(fb["requirements"]))
    return "\n".join(lines)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
    with _clients_lock:
        _clients.clear()
