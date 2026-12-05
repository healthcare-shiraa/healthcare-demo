"""تحميل الإعدادات وفصل البيئات.

لكل بيئة متغيرات باسم خاص بها: HC_TEST_*, HC_DEV_*, HC_DEMO_*.
التطبيق في بيئة ما لا يقرأ إلا متغيرات بيئته، فلا يمكنه استخدام بيانات اعتماد
بيئة أخرى بالخطأ. ويُتحقق أيضًا من اسم البيئة المحفوظ داخل قاعدة البيانات نفسها.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import re
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ConfigError
from .known_test_secrets import forbidden_here
from hc.i18n import Msg

_log = logging.getLogger(__name__)

VALID_ENVS = ("test", "dev", "demo")
MIN_KEY_LEN = 32


@dataclass(frozen=True)
class Config:
    env: str
    database_url: str
    audit_hmac_key: bytes
    display_tz: str
    admin_database_url: str | None = None
    allow_illustrative: bool = False
    # كلمات سر الحسابات التجريبية العامة (دور ← كلمة السر). تبقى في الخادم ولا تُطبع.
    trial_passwords: dict = field(default_factory=dict, repr=False, compare=False)
    # ميزة «اشرح لي هذا التنبيه»: المزوّد يُختار بـ HC_<ENV>_AI_PROVIDER = groq | anthropic | off
    # (غيابه يعني groq). لكل مزوّد مفتاحه ونموذجه المستقلان من أسرار Streamlit أو متغيرات البيئة فقط:
    #   groq:      HC_<ENV>_GROQ_API_KEY (gsk_…)        و HC_<ENV>_GROQ_MODEL
    #   anthropic: HC_<ENV>_ANTHROPIC_API_KEY (sk-ant-…) و HC_<ENV>_ANTHROPIC_MODEL
    # اسم النموذج إلزامي: لا نموذج افتراضي ولا افتراض أن أسماء النماذج أو قدراتها متطابقة بين المزودين.
    # يُقرأ مفتاح المزوّد المختار فقط، فلا يُرسل مفتاح مزوّد إلى غيره. الاسمان القديمان HC_<ENV>_AI_API_KEY
    # و HC_<ENV>_AI_MODEL لا يُقرآن إطلاقًا. أي خلل يعطّل الميزة وحدها (ai_disabled_reason) ولا يوقف التطبيق.
    ai_api_key: str | None = field(default=None, repr=False, compare=False)
    ai_model: str | None = None
    ai_provider: str | None = "Groq"       # "Groq" | "Anthropic" | None (معطّل بالإعداد off)
    ai_disabled_reason: str | None = None   # رمز فقط (انظر AI_DISABLED_REASONS)، لا يحتوي أي جزء من المفتاح


# أسباب تعطيل ميزة الشرح بسبب الإعدادات. رموز ثابتة؛ لا تحمل أي قيمة من الأسرار.
AI_DISABLED_REASONS = ("key_missing", "key_empty", "key_whitespace", "key_bad_format",
                       "model_missing", "model_empty", "model_whitespace", "model_bad_format",
                       "provider_off", "provider_unknown")
# المزودون المدعومون: الاسم المعروض، وبادئة أسماء الإعدادات، وصيغة المفتاح (للتحقق من الشكل فقط قبل أي إرسال)
AI_PROVIDERS = {
    "groq": ("Groq", "GROQ", re.compile(r"gsk_[A-Za-z0-9_-]{20,200}")),
    "anthropic": ("Anthropic", "ANTHROPIC", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,300}")),
}
DEFAULT_AI_PROVIDER = "groq"
_GROQ_KEY_RE = AI_PROVIDERS["groq"][2]
_MODEL_RE = re.compile(r"[A-Za-z0-9._/:-]{1,100}")


def _check_ai_value(raw, kind: str, pattern: re.Pattern) -> str | None:
    """يعيد رمز سبب التعطيل أو None إن كانت القيمة صالحة. لا يرفع استثناء أبدًا، ولا يعيد القيمة نفسها."""
    if raw is None:
        return f"{kind}_missing"
    if not isinstance(raw, str):              # قيمة TOML غير نصية (رقم، أو قائمة، أو قسم)
        return f"{kind}_bad_format"
    if raw.strip() == "":
        return f"{kind}_empty"
    if raw != raw.strip() or any(c.isspace() for c in raw):
        return f"{kind}_whitespace"
    if not pattern.fullmatch(raw):
        return f"{kind}_bad_format"
    return None


def _var(env: str, name: str) -> str:
    return f"HC_{env.upper()}_{name}"


def load_config(source: Mapping[str, str], *, for_app: bool = True) -> Config:
    env = (source.get("HC_ENV") or "").strip()
    if env not in VALID_ENVS:
        raise ConfigError(Msg('HC_ENV يجب أن يكون واحدًا من {VALID_ENVS}', VALID_ENVS=VALID_ENVS))

    url = source.get(_var(env, "DATABASE_URL"))
    if not url:
        raise ConfigError(Msg('المتغير {var} غير موجود', var=_var(env, 'DATABASE_URL')))

    key = source.get(_var(env, "AUDIT_HMAC_KEY")) or ""
    if len(key) < MIN_KEY_LEN:
        raise ConfigError(Msg('{var} مفقود أو أقصر من {MIN_KEY_LEN} حرفًا', var=_var(env, 'AUDIT_HMAC_KEY'), MIN_KEY_LEN=MIN_KEY_LEN))

    if forbidden_here(key, env):
        raise ConfigError(Msg('{var} يساوي مفتاحًا من ملفات الاختبار المنشورة؛ استخدم مفتاحًا عشوائيًا خاصًا بهذه البيئة', var=_var(env, 'AUDIT_HMAC_KEY')))

    tz = source.get("HC_DISPLAY_TZ")
    if not tz:
        raise ConfigError("HC_DISPLAY_TZ غير محدد (مثال: Asia/Aden)")
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ConfigError(Msg('منطقة زمنية غير معروفة: {tz}', tz=tz)) from e

    if env == "demo" and not url.startswith(("postgresql", "postgres://")):
        # SQLite على الاستضافة لا يضمن بقاء البيانات؛ لا نسمح بادعاء الحفظ الدائم.
        raise ConfigError("بيئة demo تتطلب قاعدة PostgreSQL")

    # لا يجوز أن تتشارك بيئتان قاعدة البيانات نفسها.
    for other in VALID_ENVS:
        if other != env:
            other_url = source.get(_var(other, "DATABASE_URL"))
            if other_url and other_url == url:
                raise ConfigError(Msg('عنوان قاعدة {env} مطابق لعنوان قاعدة {other}', env=env, other=other))

    if for_app:
        # مفتاح البصمة المرجعية الخارجية يجب ألا يكون في متناول التطبيق.
        leaked = [k for k in source.keys() if "ANCHOR" in k.upper()]
        if leaked:
            raise ConfigError("مفتاح البصمة المرجعية لا يجوز أن يكون ضمن إعدادات التطبيق: " + ", ".join(leaked))

    admin_url = source.get(_var(env, "ADMIN_DATABASE_URL"))
    if for_app:
        admin_url = None  # التطبيق لا يستخدم حساب المالك أبدًا

    # القواعد التوضيحية: بيئة demo فقط، وبالقيمة "true" حرفيًا. أي قيمة أخرى ترفض صراحة.
    flag = source.get("HC_DEMO_ALLOW_ILLUSTRATIVE_RULES")
    if flag is not None and env != "demo":
        raise ConfigError("HC_DEMO_ALLOW_ILLUSTRATIVE_RULES مسموح في بيئة demo فقط")
    if flag is not None and flag not in ("true", "false"):
        raise ConfigError("HC_DEMO_ALLOW_ILLUSTRATIVE_RULES يجب أن يكون true أو false")
    # الحسابات التجريبية العامة: HC_<ENV>_TRIAL_PW_<ROLE>. اختيارية؛ الدور الذي لا كلمة سر له لا يظهر زره.
    trial = {}
    for role in ("registration", "doctor", "pharmacist", "nurse"):
        name = _var(env, f"TRIAL_PW_{role.upper()}")
        pw = source.get(name)
        if pw is None or pw == "":
            continue
        if len(pw) < 12 or len(pw.encode("utf-8")) > 72:
            raise ConfigError(Msg('{name}: كلمة السر يجب أن تكون من 12 حرفًا على الأقل و72 بايت على الأكثر', name=name))
        if forbidden_here(pw, env):
            raise ConfigError(Msg('{name} يساوي قيمة من ملفات الاختبار المنشورة؛ استخدم قيمة عشوائية', name=name))
        trial[role] = pw

    # ميزة الشرح: لا ConfigError هنا إطلاقًا. أي خلل يعطّل الميزة وحدها ويُسجَّل برمز السبب فقط.
    # يُقرأ مفتاح المزوّد المختار وحده، وصيغته يجب أن تطابق ذلك المزوّد؛ أي قيمة أخرى لا تُستخدم ولا تُرسل.
    raw_provider = source.get(_var(env, "AI_PROVIDER"))
    pcode = (str(raw_provider).strip().lower() if raw_provider not in (None, "") else DEFAULT_AI_PROVIDER)
    ai_provider = None
    if pcode in ("off", "none", "disabled", "false", "0"):
        ai_reason = "provider_off"
    elif pcode not in AI_PROVIDERS:
        ai_reason = "provider_unknown"
    else:
        ai_provider, prefix, key_re = AI_PROVIDERS[pcode]
        raw_key, raw_model = source.get(_var(env, f"{prefix}_API_KEY")), source.get(_var(env, f"{prefix}_MODEL"))
        ai_reason = _check_ai_value(raw_key, "key", key_re) or _check_ai_value(raw_model, "model", _MODEL_RE)
    ai_key = raw_key if ai_reason is None else None
    ai_model = raw_model if ai_reason is None else None
    if ai_reason is not None and ai_reason not in ("key_missing", "provider_off"):
        # مفتاح غائب هو الوضع العادي (الميزة غير مستخدمة)؛ غيره خطأ إعداد يستحق التسجيل — برمز السبب فقط
        _log.warning("ai explain disabled by configuration: %s", ai_reason)

    return Config(env=env, database_url=url, audit_hmac_key=key.encode("utf-8"),
                  display_tz=tz, admin_database_url=admin_url, allow_illustrative=(flag == "true"),
                  trial_passwords=trial, ai_api_key=ai_key, ai_model=ai_model, ai_provider=ai_provider,
                  ai_disabled_reason=ai_reason)
