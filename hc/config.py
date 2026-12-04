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
    # ميزة «اشرح لي هذا التنبيه»: المزوّد Groq (الطبقة المجانية). المفتاح من أسرار Streamlit فقط
    # (HC_<ENV>_GROQ_API_KEY) واسم النموذج (HC_<ENV>_GROQ_MODEL) إلزامي معه: لا نموذج افتراضي ولا افتراض للإتاحة.
    # بدونهما تبقى الميزة معطّلة ويعمل التطبيق كما هو. المفتاح لا يُطبع ولا يُسجَّل.
    # الأسماء القديمة HC_<ENV>_AI_API_KEY / HC_<ENV>_AI_MODEL لا تُقرأ إطلاقًا، فلا يُرسل مفتاح مزوّد سابق إلى Groq.
    # أي خلل في هذين الإعدادين يعطّل الميزة وحدها (ai_disabled_reason) ولا يوقف التطبيق أبدًا.
    ai_api_key: str | None = field(default=None, repr=False, compare=False)
    ai_model: str | None = None
    ai_provider: str = "Groq"
    ai_disabled_reason: str | None = None   # رمز فقط (انظر AI_DISABLED_REASONS)، لا يحتوي أي جزء من المفتاح


# أسباب تعطيل ميزة الشرح بسبب الإعدادات. رموز ثابتة؛ لا تحمل أي قيمة من الأسرار.
AI_DISABLED_REASONS = ("key_missing", "key_empty", "key_whitespace", "key_bad_format",
                       "model_missing", "model_empty", "model_whitespace", "model_bad_format")
_GROQ_KEY_RE = re.compile(r"gsk_[A-Za-z0-9_-]{20,200}")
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
        raise ConfigError(f"HC_ENV يجب أن يكون واحدًا من {VALID_ENVS}")

    url = source.get(_var(env, "DATABASE_URL"))
    if not url:
        raise ConfigError(f"المتغير {_var(env, 'DATABASE_URL')} غير موجود")

    key = source.get(_var(env, "AUDIT_HMAC_KEY")) or ""
    if len(key) < MIN_KEY_LEN:
        raise ConfigError(f"{_var(env, 'AUDIT_HMAC_KEY')} مفقود أو أقصر من {MIN_KEY_LEN} حرفًا")

    if forbidden_here(key, env):
        raise ConfigError(f"{_var(env, 'AUDIT_HMAC_KEY')} يساوي مفتاحًا من ملفات الاختبار المنشورة؛ "
                          "استخدم مفتاحًا عشوائيًا خاصًا بهذه البيئة")

    tz = source.get("HC_DISPLAY_TZ")
    if not tz:
        raise ConfigError("HC_DISPLAY_TZ غير محدد (مثال: Asia/Aden)")
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ConfigError(f"منطقة زمنية غير معروفة: {tz}") from e

    if env == "demo" and not url.startswith(("postgresql", "postgres://")):
        # SQLite على الاستضافة لا يضمن بقاء البيانات؛ لا نسمح بادعاء الحفظ الدائم.
        raise ConfigError("بيئة demo تتطلب قاعدة PostgreSQL")

    # لا يجوز أن تتشارك بيئتان قاعدة البيانات نفسها.
    for other in VALID_ENVS:
        if other != env:
            other_url = source.get(_var(other, "DATABASE_URL"))
            if other_url and other_url == url:
                raise ConfigError(f"عنوان قاعدة {env} مطابق لعنوان قاعدة {other}")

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
            raise ConfigError(f"{name}: كلمة السر يجب أن تكون من 12 حرفًا على الأقل و72 بايت على الأكثر")
        if forbidden_here(pw, env):
            raise ConfigError(f"{name} يساوي قيمة من ملفات الاختبار المنشورة؛ استخدم قيمة عشوائية")
        trial[role] = pw

    # ميزة الشرح: لا ConfigError هنا إطلاقًا. أي خلل يعطّل الميزة وحدها ويُسجَّل برمز السبب فقط.
    # المفتاح بصيغة Groq (gsk_…)، بلا مسافات؛ أي قيمة أخرى (مثل مفتاح مزوّد آخر) لا تُستخدم ولا تُرسل إلى أي مكان.
    raw_key, raw_model = source.get(_var(env, "GROQ_API_KEY")), source.get(_var(env, "GROQ_MODEL"))
    ai_reason = _check_ai_value(raw_key, "key", _GROQ_KEY_RE) or _check_ai_value(raw_model, "model", _MODEL_RE)
    ai_key = raw_key if ai_reason is None else None
    ai_model = raw_model if ai_reason is None else None
    if ai_reason is not None and ai_reason != "key_missing":
        # مفتاح غائب هو الوضع العادي (الميزة غير مستخدمة)؛ غيره خطأ إعداد يستحق التسجيل — برمز السبب فقط
        _log.warning("ai explain disabled by configuration: %s", ai_reason)

    return Config(env=env, database_url=url, audit_hmac_key=key.encode("utf-8"),
                  display_tz=tz, admin_database_url=admin_url, allow_illustrative=(flag == "true"),
                  trial_passwords=trial, ai_api_key=ai_key, ai_model=ai_model, ai_disabled_reason=ai_reason)
