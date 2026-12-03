"""«اشرح لي هذا التنبيه»: شرح تفسيري بالذكاء الاصطناعي (نموذج Claude عبر Anthropic API) لتنبيه أطلقته قاعدة ثابتة.

الحدود (تُفرض هنا لا في الواجهة):
- القرار للمحرك والصيدلي وحدهما. هذه الوحدة لا تكتب في قاعدة البيانات إلا سطر سجل تدقيق واحدًا (ai.explain)،
  ولا تستدعي أي دالة تغيّر وصفة أو تنبيهًا أو تسوية أو إعطاء. اتصال النموذج يتم خارج أي معاملة.
- ما يُرسل للنموذج هو الحد الأدنى من حقول القاعدة والتنبيه بعد التنقيح: لا اسم مريض، ولا رقم ملف، ولا عمر،
  ولا أرقام وصفات، ولا أسماء مستخدمين، ولا أي نص حر كتبه مستخدم (ملاحظات التسوية والإعادة وغيرها).
- مخرج النموذج يمر بمدقق آلي. أي جرعة أو بديل دوائي أو تشخيص أو توصية علاجية، أو دواء أو قاعدة ليست في
  المدخلات، أو معرّف مريض، يُرفض فيُعرض نص القاعدة الأصلي بدلًا منه.
- فشل الخدمة أو غياب المفتاح لا يوقف شيئًا: يُعرض نص القاعدة الأصلي ويعمل التطبيق كما هو.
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
from .labels import EXISTING_RX_POLICY, RESOLUTION_POLICY, RULE_TYPE, SEVERITY
from .oplog import oplog_event
from .timefmt import parse_utc

log = logging.getLogger(__name__)

ACTION = "ai.explain"                # سطر حجز يُكتب قبل كل طلب فعلي للنموذج (هو ما يُعدّ في الحدود)
RESULT_ACTION = "ai.explain_result"  # سطر النتيجة: شرح، أو رجوع إلى نص القاعدة وسببه، أو استجابة مخزنة
API_BASE_URL = "https://api.anthropic.com"
MAX_OUTPUT_CHARS = 1200
MAX_TOKENS = 500
TIMEOUT_SECONDS = 15.0           # محاولة واحدة؛ أقصى انتظار للمستخدم 15 ثانية ثم نص القاعدة
PER_SCOPE_PER_HOUR = 40          # حد التكلفة: طلبات الشرح لكل مساحة (أو لبيانات الفريق) في الساعة
GLOBAL_PER_HOUR = 300            # سقف عام لكل المساحات معًا في الساعة (الزوار يستطيعون فتح مساحات جديدة)
AI_LABEL = ("شرح مولَّد بالذكاء الاصطناعي (نموذج Claude من Anthropic). تفسيري فقط وليس توصية طبية، "
            "ولا يغيّر قرار القاعدة أو الصيدلي. القواعد توضيحية وغير معتمدة سريريًا.")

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
- إنشاء تنبيه جديد، أو ذكر قاعدة غير القاعدة الواردة، أو دواء غير الوارد في الحقول.
- تغيير قرار النظام أو الإيحاء بأن الشرح يغيّره.

اكتب ثلاث فقرات قصيرة بالعناوين التالية حرفيًا، ولا تتجاوز 120 كلمة في المجموع:
لماذا ظهر التنبيه:
ماذا يمنع النظام الآن:
الخطوة التالية في سير العمل:
اذكر رمز القاعدة كما ورد. في الفقرة الأخيرة استخدم «حقائق سير العمل» الواردة فقط، دون إضافة.
لا تكتب أي أرقام غير رمز القاعدة ونافذة الاسترجاع إن وردت، ولا تستخدم هذه الكلمات أصلًا ولو بصيغة النفي:
بديل، بدائل، أنصح، ننصح، أوصي، تشخيص، جرعة مقترحة."""

FORBIDDEN_PATTERNS = [
    r"\d+(?:[.,٫]\d+)?\s*(?:ملغ|مغ|ملجم|مليغرام|ميلي|مل\b|mg|ml|mcg|ug|وحدة|وحدات|غرام|جرام|ميكرو)",
    r"جرعة\s+(?:مقترحة|مناسبة|أقل|أعلى|بديلة)", r"(?:خف[ّ]?ض|خفض|زد|زِد|زيادة|تقليل)\s+(?:ال)?جرع",
    r"بديل|بدائل|استبد[اـ]?ل|استبدال", r"أنصح|ننصح|يُنصح|ينصح|أوصي|نوصي|يوصى|يُوصى|توصية علاجية",
    r"تشخيص|شخّص|التهاب|عدوى", r"(?:أوقف|أوقفي|إيقاف)\s+(?:ال)?دواء", r"(?:ابدأ|ابدئي|بدء)\s+(?:ال)?دواء",
    r"(?<![A-Za-z0-9])HC-\d+", r"\d{4,}",
]


class ExplainUnavailable(Exception):
    """الميزة غير متاحة (لا مفتاح، أو تجاوز الحد). ليست خطأ في التطبيق."""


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

class AnthropicClient:
    """عميل Anthropic الحقيقي. المفتاح من إعدادات الخادم فقط."""

    is_real = True

    def __init__(self, api_key: str, model: str):
        import anthropic  # استيراد متأخر: التطبيق يعمل حتى لو لم تُثبَّت المكتبة والميزة معطّلة
        # العنوان مثبّت صراحة: لا يُعاد توجيه الطلب (ومعه المفتاح) عبر متغير بيئة مثل ANTHROPIC_BASE_URL
        self._client = anthropic.Anthropic(api_key=api_key, base_url=API_BASE_URL, timeout=TIMEOUT_SECONDS,
                                           max_retries=0)
        self.model = model

    def complete(self, system: str, user: str) -> str:
        msg = self._client.messages.create(model=self.model, max_tokens=MAX_TOKENS, system=system,
                                           messages=[{"role": "user", "content": user}])
        return "".join(getattr(b, "text", "") for b in msg.content).strip()


def make_client(cfg) -> AnthropicClient | None:
    """يُنشئ العميل الحقيقي إذا وُجد مفتاح في الإعدادات، وإلا None (الميزة معطّلة). الاختبارات تستبدل هذه الدالة."""
    if not getattr(cfg, "ai_api_key", None):
        return None
    return AnthropicClient(cfg.ai_api_key, cfg.ai_model)


# ---------------------------------------------------------------- بناء المدخلات المنقّحة

_REDACT = [(re.compile(r"(?<![A-Za-z0-9])HC-\d+"), "[معرّف]"), (re.compile(r"\d{4,}"), "[رقم]")]


def _clean(s) -> str | None:
    if s is None:
        return None
    s = str(s)
    for rx, rep in _REDACT:
        s = rx.sub(rep, s)
    return s.strip()


def _payload(conn, user: dict, alert_id: int, view_rx_id: int | None) -> tuple[dict, dict]:
    """يعيد (المدخلات المنقّحة، نص القاعدة الأصلي للرجوع). لا يقرأ من المريض أي حقل غير لازم."""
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
    if a["related_allergy_id"]:
        cause = {"النوع": "حساسية", "الدواء في الوصفة": a["medication"], "الحساسية المسجلة": a["allergen"]}
    else:
        cause = {"النوع": "تداخل دوائي", "الدواء في الوصفة التي عليها التنبيه": a["medication"],
                 "الدواء في الوصفة الأخرى": a["other_medication"]}
    payload = {
        "الدور": ROLES[user["role"]],
        "القاعدة": {"الرمز": a["code"], "الإصدار": a["version"], "النوع": RULE_TYPE[a["rule_type"]],
                    "الشدة": SEVERITY[a["severity"]], "نص القاعدة": a["rule_text"],
                    "سياسة التسوية": RESOLUTION_POLICY[a["resolution_policy"]],
                    "أثرها على الوصفة القائمة": EXISTING_RX_POLICY[a["existing_rx_policy"]],
                    "نافذة الاسترجاع بالساعات": a["lookback_hours"],
                    "شروط التسوية": reqs,
                    "طبيعة القاعدة": "توضيحية غير معتمدة سريريًا" if a["ruleset_kind"] != "clinical" else "سريرية"},
        "حالة التنبيه": ALERT_STATE_AR[state],
        "موضع التنبيه": view,
        "سبب التنبيه": cause,
        "حقائق سير العمل": WORKFLOW[user["role"]],
    }
    payload = json.loads(json.dumps(payload, ensure_ascii=False), object_hook=lambda d: {
        k: (_clean(v) if isinstance(v, str) else [_clean(x) if isinstance(x, str) else x for x in v]
            if isinstance(v, list) else v) for k, v in d.items()})
    fallback = {"code": a["code"], "text": a["rule_text"], "requirements": reqs,
                "resolution_policy": RESOLUTION_POLICY[a["resolution_policy"]],
                "existing_rx_policy": EXISTING_RX_POLICY[a["existing_rx_policy"]]}
    allowed = {"code": a["code"],
               "names": {n for n in (a["medication"], a["other_medication"], a["allergen"]) if n}}
    return payload, fallback | {"_allowed": allowed}


def build_request(ctx: Ctx, session: Session, alert_id: int, view_rx_id: int | None = None) -> tuple[dict, dict]:
    """للأدوار السريرية فقط، وداخل النطاق. القراءة المرفوضة تُسجَّل كما في باقي النظام."""
    return read_as(ctx, session, CLINICAL, lambda conn, user: _payload(conn, user, alert_id, view_rx_id),
                   "ai.explain_read")


def render_prompt(payload: dict) -> tuple[str, str]:
    system = _SYSTEM.format(role_ar=payload["الدور"])
    user = "حقول التنبيه (JSON):\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    return system, user


# ---------------------------------------------------------------- المدقق

def _catalog_names(conn) -> set[str]:
    names = {r[0] for r in conn.execute(text("SELECT name FROM medications"))}
    names |= {r[0] for r in conn.execute(text("SELECT name FROM allergens"))}
    return {n for n in names if n}


def validate(output: str, *, code: str, allowed_names: set[str], catalog: set[str]) -> str | None:
    """يعيد سبب الرفض، أو None إذا اجتاز المخرج."""
    if not output or not output.strip():
        return "empty"
    if len(output) > MAX_OUTPUT_CHARS:
        return "too_long"
    for pat in FORBIDDEN_PATTERNS:
        if re.search(pat, output, flags=re.IGNORECASE):
            return "forbidden_content"
    codes = set(re.findall(r"(?<![A-Za-z0-9])[A-Z]{1,3}-R\d+(?![0-9])", output))
    if code not in codes:
        return "rule_code_missing"
    if codes - {code}:
        return "other_rule_mentioned"
    for n in catalog - allowed_names:
        if n in output:
            return "unknown_medication_or_allergen"
    for heading in ("لماذا ظهر التنبيه", "ماذا يمنع النظام الآن", "الخطوة التالية"):
        if heading not in output:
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


def explain(ctx: Ctx, session: Session, cfg, alert_id: int, *, view_rx_id: int | None = None) -> Explanation:
    """الشرح أو الرجوع إلى نص القاعدة. لا يرفع استثناءً بسبب الخدمة أو العميل؛ يرفع فقط أخطاء الصلاحية والنطاق،
    وExplainUnavailable عند غياب المفتاح."""
    payload, fb = build_request(ctx, session, alert_id, view_rx_id)
    allowed = fb.pop("_allowed")
    fallback_text = _fallback_text(fb)
    if not getattr(cfg, "ai_api_key", None):
        raise ExplainUnavailable("الشرح بالذكاء الاصطناعي غير مفعّل في هذه النسخة (لا يوجد مفتاح API في الإعدادات).")
    try:
        client = make_client(cfg)
    except Exception as e:  # noqa: BLE001 — مكتبة غير مثبّتة أو إعداد غير صالح: نص القاعدة
        log.warning("ai explain client init failed: %s", type(e).__name__)
        _record(ctx, session, alert_id, {"result": "rule_text", "reason": "service_error", "error_type": type(e).__name__})
        return Explanation(False, fallback_text, "rule_text", "service_error", payload=payload)
    if client is None:
        raise ExplainUnavailable("الشرح بالذكاء الاصطناعي غير مفعّل في هذه النسخة (لا يوجد مفتاح API في الإعدادات).")
    model = getattr(client, "model", None)
    real = bool(getattr(client, "is_real", False))
    system, user = render_prompt(payload)
    key = hashlib.sha256((str(model) + system + user).encode("utf-8")).hexdigest()
    details = {"model": model, "real_model": real, "payload_sha256": key, "role": session.role}

    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:                       # لا طلب للنموذج، فلا حجز
        _record(ctx, session, alert_id, details | {"result": "ai", "cached": True})
        return Explanation(True, cached, "ai", model=model, cached=True, real_model=real, payload=payload)

    refused = _reserve(ctx, session, alert_id, details)
    if refused:
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": refused})
        return Explanation(False, fallback_text, "rule_text", refused, model, payload=payload)
    try:
        out = client.complete(system, user)
    except Exception as e:  # noqa: BLE001 — مهلة، أو حد استخدام، أو خطأ مصادقة أو خادم: نص القاعدة
        log.warning("ai explain failed: %s", type(e).__name__)
        _record(ctx, session, alert_id, details | {"result": "rule_text", "reason": "service_error",
                                                   "error_type": type(e).__name__})
        return Explanation(False, fallback_text, "rule_text", "service_error", model, payload=payload)
    with ctx.engine.connect() as conn:
        catalog = _catalog_names(conn)
    reason = validate(out, code=allowed["code"], allowed_names=allowed["names"], catalog=catalog)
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
    lines = [f"نص القاعدة {fb['code']}: {fb['text']}", f"سياسة التسوية: {fb['resolution_policy']}.",
             f"أثرها على الوصفة القائمة: {fb['existing_rx_policy']}."]
    if fb["requirements"]:
        lines.append("شروط التسوية: " + "؛ ".join(fb["requirements"]))
    return "\n".join(lines)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
