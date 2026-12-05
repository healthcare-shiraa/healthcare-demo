"""الحسابات التجريبية العامة لزوار الموقع.

- أربعة حسابات منفصلة، حساب لكل دور، ومنفصلة عن حسابات الفريق.
- تُنشأ من سكربت المالك فقط (scripts/manage_users.py create-trial) وتُسجَّل في
  جدول public_trial_accounts. التطبيق لا يملك صلاحية الكتابة في هذا الجدول.
- الدخول إليها بزر «جرّب كـ…» فقط: الخادم يقرأ كلمة السر من إعدادات الخادم
  ويمررها لمسار الدخول الحقيقي نفسه (bcrypt + سجل التدقيق). كلمة السر لا تُرسل
  إلى المتصفح ولا تُعرض. محاولة إدخالها يدويًا في نموذج الدخول تُرفض.
- قيود إضافية تُفرض في الخادم على هذه الحسابات (انظر patients.py).
"""
from __future__ import annotations

from sqlalchemy import text
from hc.i18n import Msg

TRIAL_USERNAMES = {
    "registration": "try.reg",
    "doctor": "try.dr",
    "pharmacist": "try.ph",
    "nurse": "try.rn",
}
TRIAL_FULL_NAMES = {
    "registration": "زائر تجريبي — موظف تسجيل",
    "doctor": "زائر تجريبي — طبيب",
    "pharmacist": "زائر تجريبي — صيدلي",
    "nurse": "زائر تجريبي — ممرض",
}
TRIAL_PREFIX = "try."

# أسماء اصطناعية ثابتة. الحساب التجريبي العام لا يكتب اسم مريض بنفسه، بل يختار من هذه القائمة،
# حتى لا يُدخل زائر اسم شخص حقيقي في موقع عام.
SYNTHETIC_NAMES = (
    "ليلى عبدالله (اصطناعي)", "سالم ناصر (اصطناعي)", "هدى سعيد (اصطناعي)", "فهد عمر (اصطناعي)",
    "نورة خالد (اصطناعي)", "ماجد يوسف (اصطناعي)", "ريم أحمد (اصطناعي)", "طارق حسن (اصطناعي)",
    "منى إبراهيم (اصطناعي)", "بدر علي (اصطناعي)", "سلمى فيصل (اصطناعي)", "وليد سامي (اصطناعي)",
)

# حدود محاولات الدخول (لكل اسم مستخدم)
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_MINUTES = 15
# حد عام لدخول الزوار بأزرار التجربة (كل الحسابات التجريبية معًا) لمنع إغراق السجل آليًا
TRIAL_LOGINS_PER_MINUTE = 30
# تبديل الدور داخل مساحة واحدة: حد مستقل لكل مساحة (يُحسب من التبديلات الناجحة فقط)
TRIAL_SWITCHES_PER_SPACE_PER_MINUTE = 10
SWITCH_ACTION = "auth.trial_switch"


def is_trial_user(conn, user_id: int) -> bool:
    return conn.execute(text("SELECT 1 FROM public_trial_accounts WHERE user_id = :i"),
                        {"i": user_id}).first() is not None


# ---------------------------------------------------------------- مساحات الزوار
import hashlib  # noqa: E402
import hmac  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402

from .db import db_now  # noqa: E402
from .errors import PermissionDenied  # noqa: E402

SPACE_TTL_HOURS = 8          # عمر المساحة من إنشائها؛ بعده يُرفض أي طلب فيها
SPACES_PER_MINUTE = 20       # حد عام لإنشاء المساحات (كل الزوار معًا)
SPACES_PER_DAY = 500
_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def token_hash(token: str) -> str:
    # الرمز عشوائي بطول 256 بت، فلا حاجة لدالة بطيئة مثل bcrypt؛ نحفظ البصمة فقط
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def shift(ts: str, **delta) -> str:
    return (datetime.strptime(ts, _FMT) + timedelta(**delta)).strftime(_FMT)


def validate_space(conn, space_id, token) -> int:
    """يتحقق من رمز مساحة الزائر في كل طلب. يعيد رقم المساحة أو يرفض."""
    if not space_id or not token:
        raise PermissionDenied("الحساب التجريبي يعمل داخل مساحة تجربة. ابدأ تجربة جديدة من صفحة الدخول.",
                               code="trial_space_required")
    row = conn.execute(text(
        "SELECT s.token_hash, s.expires_at, r.space_id AS revoked FROM trial_spaces s"
        " LEFT JOIN trial_space_revocations r ON r.space_id = s.id WHERE s.id = :i"), {"i": space_id}).mappings().first()
    if row is None or not hmac.compare_digest(row["token_hash"], token_hash(token)):
        raise PermissionDenied("جلسة التجربة غير صالحة. ابدأ تجربة جديدة من صفحة الدخول.",
                               code="trial_space_invalid", details={"space_id": space_id})
    if row["revoked"] is not None:
        raise PermissionDenied("انتهت هذه التجربة. ابدأ تجربة جديدة من صفحة الدخول.",
                               code="trial_space_ended", details={"space_id": space_id})
    if db_now(conn) >= row["expires_at"]:
        raise PermissionDenied(Msg('انتهت مدة التجربة ({SPACE_TTL_HOURS} ساعات). ابدأ تجربة جديدة من صفحة الدخول.', SPACE_TTL_HOURS=SPACE_TTL_HOURS),
                               code="trial_space_expired", details={"space_id": space_id})
    return int(space_id)
