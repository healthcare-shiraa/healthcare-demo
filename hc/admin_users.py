"""إدارة الحسابات — للسكربت الخارجي فقط (scripts/manage_users.py).

لا يستورد التطبيق (app.py) هذا الملف. في PostgreSQL يتطلب حساب المالك (admin)
لأن حساب التطبيق لا يملك INSERT/UPDATE على جدول users أصلًا.
لا توجد كلمة سر افتراضية في أي مكان: كل كلمة سر تُدخل يدويًا عند التشغيل.
"""
from __future__ import annotations

import re

from sqlalchemy import text

from .audit import ActionResult, Actor, Ctx, run_action
from .auth import ROLES, _check_password, hash_password
from .db import db_now
from .errors import Conflict, NotFound, ValidationFailed
from .known_test_secrets import forbidden_here
from .trial import TRIAL_FULL_NAMES, TRIAL_PREFIX, TRIAL_USERNAMES
from hc.i18n import Msg

_USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,31}$")


def _reject_test_password(ctx: Ctx, password: str) -> None:
    if forbidden_here(password, ctx.env):
        raise ValidationFailed("كلمة السر هذه من ملفات الاختبار المنشورة في المستودع، ولا يجوز استخدامها "
                               "في بيئة العرض (demo). اختر كلمة سر أخرى.", code="known_test_secret")


def _script_actor(operator: str) -> Actor:
    operator = (operator or "").strip()
    if not operator:
        raise ValidationFailed("يجب تحديد اسم المنفّذ (--operator)")
    return Actor(type="script", operator=operator, username="manage_users")


def create_user(ctx: Ctx, *, operator: str, username: str, full_name: str, role: str, password: str) -> int:
    actor = _script_actor(operator)
    username = (username or "").strip().lower()

    def fn(conn) -> ActionResult:
        if not _USERNAME_RE.match(username):
            raise ValidationFailed("اسم المستخدم: حروف إنجليزية صغيرة وأرقام، من 3 إلى 32 حرفًا، ويبدأ بحرف")
        if username.startswith(TRIAL_PREFIX):
            raise ValidationFailed(Msg('البادئة {TRIAL_PREFIX} محجوزة للحسابات التجريبية العامة (create-trial)', TRIAL_PREFIX=TRIAL_PREFIX),
                                   code="reserved_prefix")
        if role not in ROLES:
            raise ValidationFailed(Msg('دور غير معروف: {role}', role=role))
        if not (full_name or "").strip():
            raise ValidationFailed("الاسم مطلوب")
        _reject_test_password(ctx, password)
        pw_hash = hash_password(password)
        exists = conn.execute(text("SELECT 1 FROM users WHERE username=:u"), {"u": username}).first()
        if exists:
            raise Conflict("اسم المستخدم موجود مسبقًا")
        uid = conn.execute(text(
            "INSERT INTO users (username, password_hash, full_name, role) VALUES (:u, :h, :n, :r)"
            " RETURNING id"), {"u": username, "h": pw_hash, "n": full_name.strip(), "r": role}).scalar_one()
        return ActionResult(value=uid, entity_type="user", entity_id=str(uid),
                            details={"username": username, "role": role})

    return run_action(ctx, actor, "admin.user_create", fn)


def create_trial_user(ctx: Ctx, *, operator: str, role: str, password: str) -> int:
    """ينشئ الحساب التجريبي العام لدور ما ويسجله في public_trial_accounts في المعاملة نفسها.

    اسم المستخدم والاسم الظاهر ثابتان لكل دور (hc/trial.py). منفصل عن حسابات الفريق.
    """
    actor = _script_actor(operator)

    def fn(conn) -> ActionResult:
        if role not in TRIAL_USERNAMES:
            raise ValidationFailed(Msg('دور غير معروف: {role}', role=role))
        username = TRIAL_USERNAMES[role]
        _reject_test_password(ctx, password)
        existing = conn.execute(text(
            "SELECT u.id, u.role, u.is_active, u.password_hash,"
            " CASE WHEN t.user_id IS NULL THEN 0 ELSE 1 END AS registered"
            " FROM users u LEFT JOIN public_trial_accounts t ON t.user_id = u.id WHERE u.username = :u"),
            {"u": username}).mappings().first()
        if existing is not None:
            # وجود الاسم وحده لا يكفي: لا يُعدّ حسابًا تجريبيًا صالحًا إلا إذا تحقق كل شرط يتطلبه الدخول التجريبي
            d = {"username": username, "role": role}
            if not existing["registered"]:
                raise Conflict(Msg('الاسم {username} مستخدم لحساب غير مسجل كحساب تجريبي. راجعه يدويًا.', username=username),
                               code="trial_username_taken_not_trial", details=d)
            if existing["role"] != role:
                raise Conflict(Msg('الحساب التجريبي {username} مسجل بدور مختلف ({role}). راجعه يدويًا.', username=username, role=existing['role']),
                               code="trial_role_mismatch", details={**d, "existing_role": existing["role"]})
            if not existing["is_active"]:
                raise Conflict(Msg('الحساب التجريبي {username} موجود لكنه موقوف.', username=username), code="trial_exists_inactive", details=d)
            if not _check_password(password, existing["password_hash"]):
                raise Conflict(Msg('الحساب التجريبي {username} موجود بكلمة سر لا تطابق السر المُعطى.', username=username),
                               code="trial_exists_password_mismatch", details=d)
            raise Conflict(Msg('الحساب التجريبي {username} موجود مسبقًا ومطابق.', username=username), code="trial_exists", details=d)
        pw_hash = hash_password(password)
        uid = conn.execute(text(
            "INSERT INTO users (username, password_hash, full_name, role) VALUES (:u, :h, :n, :r)"
            " RETURNING id"), {"u": username, "h": pw_hash, "n": TRIAL_FULL_NAMES[role], "r": role}).scalar_one()
        conn.execute(text("INSERT INTO public_trial_accounts (user_id) VALUES (:i)"), {"i": uid})
        return ActionResult(value=uid, entity_type="user", entity_id=str(uid),
                            details={"username": username, "role": role, "public_trial": True})

    return run_action(ctx, actor, "admin.trial_user_create", fn)


def deactivate_user(ctx: Ctx, *, operator: str, username: str) -> None:
    actor = _script_actor(operator)

    def fn(conn) -> ActionResult:
        row = conn.execute(text("SELECT id, is_active FROM users WHERE username=:u"),
                           {"u": username}).mappings().first()
        if not row:
            raise NotFound("المستخدم غير موجود")
        if not row["is_active"]:
            raise Conflict("الحساب موقوف مسبقًا")
        conn.execute(text(
            "UPDATE users SET is_active = :f, deactivated_at = :t,"
            " credential_version = credential_version + 1 WHERE id = :i"),
            {"f": False, "t": db_now(conn), "i": row["id"]})
        return ActionResult(entity_type="user", entity_id=str(row["id"]), details={"username": username})

    run_action(ctx, actor, "admin.user_deactivate", fn)


def reset_password(ctx: Ctx, *, operator: str, username: str, new_password: str) -> None:
    actor = _script_actor(operator)

    def fn(conn) -> ActionResult:
        row = conn.execute(text("SELECT id FROM users WHERE username=:u"), {"u": username}).first()
        if not row:
            raise NotFound("المستخدم غير موجود")
        _reject_test_password(ctx, new_password)
        pw_hash = hash_password(new_password)
        conn.execute(text(
            "UPDATE users SET password_hash = :h, credential_version = credential_version + 1 WHERE id = :i"),
            {"h": pw_hash, "i": row[0]})
        # لا نسجل كلمة السر ولا بصمتها في السجل
        return ActionResult(entity_type="user", entity_id=str(row[0]), details={"username": username})

    run_action(ctx, actor, "admin.user_reset_password", fn)
