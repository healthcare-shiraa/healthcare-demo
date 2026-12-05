"""تسجيل الدخول وفحص الصلاحيات من جهة الخادم.

- كل عملية حساسة تستدعي require_user داخل معاملتها. هذه الدالة تقرأ المستخدم
  من قاعدة البيانات في كل مرة (لا تثق بذاكرة الجلسة)، وتتأكد أنه نشط، وأن
  credential_version لم يتغير منذ الدخول (الإيقاف أو إعادة تعيين كلمة السر
  يُبطلان الجلسات المفتوحة فورًا)، وأن دوره مسموح له بالعملية.
- لا توجد في هذا الملف أي دالة لإنشاء مستخدم أو تغيير دوره. ذلك في
  admin_users.py ويُستدعى من سكربت خارج التطبيق فقط.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Mapping

import bcrypt
from sqlalchemy import text

from .audit import ActionResult, Actor, Ctx, canonical, record_rejection, run_action
from .db import db_now
from .errors import AuthenticationFailed, Busy, PermissionDenied, ValidationFailed
from .trial import (LOGIN_MAX_FAILURES, LOGIN_WINDOW_MINUTES, SPACE_TTL_HOURS, SWITCH_ACTION, SPACES_PER_DAY, SPACES_PER_MINUTE,
                    TRIAL_LOGINS_PER_MINUTE, TRIAL_SWITCHES_PER_SPACE_PER_MINUTE, TRIAL_USERNAMES, is_trial_user, shift, token_hash, validate_space)
from hc.i18n import Msg
from hc.i18n import TrDict

ROLES = TrDict({
    "registration": "موظف التسجيل",
    "doctor": "الطبيب",
    "pharmacist": "الصيدلي السريري",
    "nurse": "الممرض",
})
ALL_ROLES = frozenset(ROLES)

MIN_PASSWORD_LEN = 12
MAX_PASSWORD_BYTES = 72  # حد خوارزمية bcrypt
# بصمة وهمية تُستخدم عند عدم وجود المستخدم، حتى يستغرق الرفض الوقت نفسه
_DUMMY_HASH = bcrypt.hashpw(b"timing-equalizer-not-a-password", bcrypt.gensalt()).decode()


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    role: str
    full_name: str
    credential_version: int
    is_trial: bool = False  # للعرض فقط؛ القيود تُفحص من القاعدة في كل عملية
    # مساحة الزائر: الرقم والرمز السري. الرمز يبقى في ذاكرة الخادم لجلسة التبويب ولا يُرسل للمتصفح.
    space_id: int | None = None
    space_token: str | None = field(default=None, repr=False, compare=False)

    def actor(self) -> Actor:
        return Actor(type="user", user_id=self.user_id, username=self.username, role=self.role)


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise ValidationFailed(Msg('كلمة السر يجب ألا تقل عن {MIN_PASSWORD_LEN} حرفًا', MIN_PASSWORD_LEN=MIN_PASSWORD_LEN))
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValidationFailed("كلمة السر أطول من الحد المسموح")


def hash_password(password: str) -> str:
    validate_password(password)
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode()


def _check_password(password: str, password_hash: str) -> bool:
    pw = password.encode("utf-8")
    if len(pw) > MAX_PASSWORD_BYTES:
        return False
    return bcrypt.checkpw(pw, password_hash.encode())


def _minutes_ago(conn, minutes: float) -> str:
    """الوقت قبل عدد من الدقائق، بنفس صيغة أوقات السجل النصية (للمقارنة النصية)."""
    now = datetime.strptime(db_now(conn), "%Y-%m-%dT%H:%M:%S.%fZ")
    return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def recent_login_failures(conn, username: str) -> int:
    return conn.execute(text(
        "SELECT count(*) FROM audit_log WHERE action = 'auth.login' AND outcome = 'denied'"
        " AND actor_username = :u AND occurred_at >= :c"),
        {"u": username, "c": _minutes_ago(conn, LOGIN_WINDOW_MINUTES)}).scalar_one()


def login(ctx: Ctx, username: str, password: str) -> Session:
    """الدخول بنموذج اسم المستخدم وكلمة السر (لحسابات الفريق).

    - بعد LOGIN_MAX_FAILURES محاولات فاشلة خلال LOGIN_WINDOW_MINUTES يُرفض الدخول لهذا الاسم
      دون فحص كلمة السر، ويُسجَّل الرفض بإجراء مستقل (auth.login_locked) لا يُحسب ضمن المحاولات،
      فتنتهي المهلة بعد آخر محاولة فاشلة حقيقية بـ LOGIN_WINDOW_MINUTES.
    - الحسابات التجريبية العامة لا تُقبل هنا؛ تدخل بزر التجربة فقط (trial_login).
    """
    username = (username or "").strip()
    actor = Actor(type="anonymous", username=username or None)

    if username:
        with ctx.engine.connect() as conn:
            failures = recent_login_failures(conn, username)
        if failures >= LOGIN_MAX_FAILURES:
            err = AuthenticationFailed(
                Msg('محاولات دخول فاشلة كثيرة لهذا الحساب. انتظر {LOGIN_WINDOW_MINUTES} دقيقة ثم أعد المحاولة.', LOGIN_WINDOW_MINUTES=LOGIN_WINDOW_MINUTES),
                code="too_many_attempts", details={"recent_failures": failures})
            record_rejection(ctx, actor, "auth.login_locked", err)
            raise err

    def fn(conn) -> ActionResult:
        row = conn.execute(text(
            "SELECT id, username, password_hash, full_name, role, is_active, credential_version"
            " FROM users WHERE username = :u"), {"u": username}).mappings().first()
        if row and is_trial_user(conn, row["id"]):
            raise AuthenticationFailed("هذا حساب تجريبي عام، ويُدخل إليه بأزرار «جرّب كـ…» في صفحة الدخول فقط.",
                                       code="trial_use_button", details={"reason": "trial_account_form_login"})
        ok = _check_password(password or "", row["password_hash"] if row else _DUMMY_HASH)
        if not row or not ok or not row["is_active"]:
            # رسالة واحدة عامة: لا نكشف هل الاسم موجود أو الحساب موقوف
            reason = "no_such_user" if not row else ("bad_password" if not ok else "inactive")
            raise AuthenticationFailed("اسم المستخدم أو كلمة السر غير صحيحة، أو الحساب موقوف.",
                                       details={"reason": reason})
        s = Session(user_id=row["id"], username=row["username"], role=row["role"],
                    full_name=row["full_name"], credential_version=row["credential_version"])
        return ActionResult(value=s, entity_type="user", entity_id=str(row["id"]))

    return run_action(ctx, actor, "auth.login", fn)


def trial_login(ctx: Ctx, role: str, trial_passwords: Mapping[str, str], *, space: tuple[int, str],
                action: str = "auth.trial_login", via: str = "trial_button") -> Session:
    """دخول زائر بحساب تجريبي عام لدور محدد.

    كلمة السر تأتي من إعدادات الخادم (trial_passwords) ولا تمر بالمتصفح. الفحص نفسه:
    bcrypt على البصمة المحفوظة، وحساب نشط، ومسجل فعلًا في public_trial_accounts، ودوره مطابق.
    كل محاولة تُسجَّل في السجل بإجراء auth.trial_login (أو auth.trial_switch عند تبديل الدور).
    space: (رقم المساحة، رمزها). الدخول التجريبي يكون دائمًا داخل مساحة صالحة (يُتحقق منها هنا).
    """
    username = TRIAL_USERNAMES.get(role)
    actor = Actor(type="anonymous", username=username)

    def fn(conn) -> ActionResult:
        if username is None or not trial_passwords.get(role):
            raise ValidationFailed("التجربة غير متاحة لهذا الدور حاليًا.", code="trial_not_configured",
                                   details={"role": role})
        space_id = validate_space(conn, space[0], space[1])
        # الحدود تُحسب من المحاولات الناجحة فقط؛ المرفوضة لا تُبقي النظام مقفلًا.
        if action == SWITCH_ACTION:
            # تبديل الدور: حد خاص بكل مساحة (الرمز في الخادم فقط، وإنشاء مساحات جديدة محدود بدوره)
            recent = conn.execute(text(
                "SELECT count(*) FROM audit_log WHERE action = :a AND outcome = 'success'"
                " AND details = :d AND occurred_at >= :c"),
                {"a": SWITCH_ACTION, "d": canonical({"space_id": space_id, "via": via}),
                 "c": _minutes_ago(conn, 1)}).scalar_one()
            if recent >= TRIAL_SWITCHES_PER_SPACE_PER_MINUTE:
                raise Busy("تبديل الأدوار متكرر جدًا في هذه التجربة. انتظر دقيقة ثم أعد المحاولة.",
                           code="trial_switch_rate_limited", details={"last_minute": recent})
        else:
            recent = conn.execute(text(
                "SELECT count(*) FROM audit_log WHERE action = 'auth.trial_login' AND outcome = 'success'"
                " AND occurred_at >= :c"), {"c": _minutes_ago(conn, 1)}).scalar_one()
            if recent >= TRIAL_LOGINS_PER_MINUTE:
                raise Busy("ضغط كبير على حسابات التجربة الآن. أعد المحاولة بعد دقيقة.",
                           code="trial_rate_limited", details={"last_minute": recent})
        row = conn.execute(text(
            "SELECT id, username, password_hash, full_name, role, is_active, credential_version"
            " FROM users WHERE username = :u"), {"u": username}).mappings().first()
        problem = None
        if row is None:
            problem = "missing"
        elif not is_trial_user(conn, row["id"]):
            problem = "not_registered_as_trial"
        elif row["role"] != role:
            problem = "role_mismatch"
        elif not row["is_active"]:
            problem = "inactive"
        elif not _check_password(trial_passwords[role], row["password_hash"]):
            problem = "password_mismatch"
        if problem:
            raise AuthenticationFailed("الحساب التجريبي لهذا الدور غير متاح حاليًا. جرّب دورًا آخر أو تواصل مع فريق المشروع.",
                                       code="trial_unavailable", details={"reason": problem, "role": role})
        s = Session(user_id=row["id"], username=row["username"], role=row["role"], full_name=row["full_name"],
                    credential_version=row["credential_version"], is_trial=True,
                    space_id=space_id, space_token=space[1])
        return ActionResult(value=s, entity_type="user", entity_id=str(row["id"]),
                            details={"via": via, "space_id": space_id})

    return run_action(ctx, actor, action, fn)


def start_trial(ctx: Ctx, role: str, trial_passwords: Mapping[str, str]) -> Session:
    """زائر يبدأ تجربة: مساحة جديدة برمز عشوائي، ثم دخول تجريبي حقيقي بالدور المختار داخلها.

    لا يُحفظ الرمز نفسه في القاعدة ولا في السجل؛ تُحفظ بصمته فقط. السيناريوهات تُزرع بعدها (scenarios.seed_space).
    """
    actor = Actor(type="anonymous", username=TRIAL_USERNAMES.get(role))

    def fn(conn) -> ActionResult:
        if role not in TRIAL_USERNAMES or not trial_passwords.get(role):
            raise ValidationFailed("التجربة غير متاحة لهذا الدور حاليًا.", code="trial_not_configured",
                                   details={"role": role})
        now = db_now(conn)
        last_min = conn.execute(text("SELECT count(*) FROM trial_spaces WHERE created_at >= :c"),
                                {"c": shift(now, minutes=-1)}).scalar_one()
        last_day = conn.execute(text("SELECT count(*) FROM trial_spaces WHERE created_at >= :c"),
                                {"c": shift(now, days=-1)}).scalar_one()
        if last_min >= SPACES_PER_MINUTE or last_day >= SPACES_PER_DAY:
            raise Busy("عدد التجارب الجديدة كبير الآن. أعد المحاولة بعد قليل.", code="trial_space_rate_limited",
                       details={"last_minute": last_min, "last_day": last_day})
        token = secrets.token_urlsafe(32)
        sid = conn.execute(text("INSERT INTO trial_spaces (token_hash, expires_at) VALUES (:h, :e) RETURNING id"),
                           {"h": token_hash(token), "e": shift(now, hours=SPACE_TTL_HOURS)}).scalar_one()
        return ActionResult(value=(sid, token), entity_type="trial_space", entity_id=str(sid),
                            details={"role": role, "ttl_hours": SPACE_TTL_HOURS})

    space = run_action(ctx, actor, "trial.space_create", fn)
    return trial_login(ctx, role, trial_passwords, space=space)


def switch_trial_role(ctx: Ctx, session: Session, role: str, trial_passwords: Mapping[str, str]) -> Session:
    """تبديل الدور داخل المساحة نفسها: خروج من الدور الحالي ثم دخول حقيقي بالدور الآخر."""
    if not session.is_trial or not session.space_id:
        raise PermissionDenied("تبديل الدور متاح في التجربة فقط.", code="not_trial")
    new = trial_login(ctx, role, trial_passwords, space=(session.space_id, session.space_token),
                      action=SWITCH_ACTION, via="role_switch")
    logout(ctx, session)
    return new


def end_trial(ctx: Ctx, session: Session) -> None:
    """«إنهاء التجربة»: يُلغى رمز المساحة فورًا في الخادم (سطر إلغاء دائم)، فيُرفض أي طلب لاحق به."""
    def fn(conn) -> ActionResult:
        user = require_user(conn, session, ALL_ROLES)
        if not user["is_trial"]:
            raise PermissionDenied("إنهاء التجربة خاص بحسابات التجربة.", code="not_trial")
        conn.execute(text("INSERT INTO trial_space_revocations (space_id) VALUES (:i)"), {"i": user["space_id"]})
        return ActionResult(entity_type="trial_space", entity_id=str(user["space_id"]))

    run_action(ctx, session.actor(), "trial.space_end", fn)


def abort_trial(ctx: Ctx, session: Session, *, reason: str, failed_steps: list[str]) -> None:
    """إلغاء مساحة فشل تجهيزها (الزرع لم يكتمل). سطر إلغاء دائم مثل «إنهاء التجربة»، بإجراء مستقل.

    لا يُحذف شيء: ما زُرع جزئيًا يبقى في القاعدة وفي السجل كما حدث (سلامة السلسلة)، لكنه غير مرئي لأحد،
    لأن كل طلب بهذه المساحة يُرفض بعد الإلغاء، ولأن الرمز لا يُسلَّم للزائر أصلًا.
    """
    def fn(conn) -> ActionResult:
        conn.execute(text("INSERT INTO trial_space_revocations (space_id) VALUES (:i)"), {"i": session.space_id})
        return ActionResult(entity_type="trial_space", entity_id=str(session.space_id),
                            details={"reason": reason, "failed_steps": failed_steps[:10]})

    run_action(ctx, session.actor(), "trial.space_abort", fn)


def logout(ctx: Ctx, session: Session) -> None:
    run_action(ctx, session.actor(), "auth.logout",
               lambda conn: ActionResult(entity_type="user", entity_id=str(session.user_id)))


def require_user(conn, session: Session | None, allowed_roles: frozenset[str] | set[str]) -> dict:
    """يُستدعى داخل معاملة العملية. يرفع PermissionDenied عند أي مخالفة."""
    if session is None:
        raise PermissionDenied("يجب تسجيل الدخول أولًا.")
    row = conn.execute(text(
        "SELECT u.id, u.username, u.role, u.is_active, u.credential_version,"
        " CASE WHEN t.user_id IS NULL THEN 0 ELSE 1 END AS is_trial"
        " FROM users u LEFT JOIN public_trial_accounts t ON t.user_id = u.id WHERE u.id = :i"),
        {"i": session.user_id}).mappings().first()
    if row is None or not row["is_active"]:
        raise PermissionDenied("الحساب موقوف أو غير موجود. أعد تسجيل الدخول.",
                               code="inactive_or_missing", details={"user_id": session.user_id})
    if row["credential_version"] != session.credential_version:
        raise PermissionDenied("انتهت صلاحية الجلسة (تغيّرت بيانات الدخول). أعد تسجيل الدخول.",
                               code="stale_session", details={"user_id": session.user_id})
    # مساحة الزائر تُفحص في كل طلب (الرمز، والإلغاء، وانتهاء المدة) قبل أي صلاحية أخرى
    space_id = validate_space(conn, session.space_id, session.space_token) if row["is_trial"] else None
    if row["role"] not in allowed_roles:
        raise PermissionDenied("ليست لديك صلاحية لهذه العملية.",
                               code="role_not_allowed",
                               details={"role": row["role"], "allowed": sorted(allowed_roles)})
    out = dict(row)
    out["is_trial"] = bool(out["is_trial"])
    out["space_id"] = space_id  # None = نطاق الفريق
    return out
