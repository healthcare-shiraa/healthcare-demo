"""الفحوص الإلزامية قبل تحديث مخطط healthcare-preview. قراءة فقط: لا يكتب في القاعدة ولا في Neon.

    python ops/preview_db/preflight.py --mode initial
    python ops/preview_db/preflight.py --mode recheck     (يقارن بالحالة المحفوظة في EXPECTED_STATE)

يكتب الحالة (أعداد وبصمات، بلا أسرار) في مخرج GitHub «state»، ويخرج برمز غير صفري عند فشل أي شرط.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from common import (ADMIN_USER, EXPECTED_DB_ENV, ROLE_RE, UPGRADE_ITEMS, Abort, Report, audit_summary,
                    dump_state, expected_grants, hc_source, load_secrets, ownership_problems, role_grants,
                    set_output, table_fingerprints)

from sqlalchemy import text  # noqa: E402

from hc.audit import verify_chain  # noqa: E402
from hc.config import load_config  # noqa: E402
from hc.db import make_engine, read_db_env  # noqa: E402
from hc.errors import ConfigError  # noqa: E402
from hc.schema import APP_GRANTS, missing_tables  # noqa: E402

COMPARED_KEYS = ("audit_count", "last_seq", "last_hash", "tables", "grants_before", "missing", "app_role",
                 "host_fp", "neon_branch_id")


def run(mode: str, allow_local_without_neon: bool) -> int:
    rep = Report("فحوص ما قبل التحديث" if mode == "initial" else "إعادة الفحص قبل التحديث مباشرة")
    exp_branch = os.environ.get("EXPECTED_NEON_BRANCH", "healthcare-preview")
    exp_audit = int(os.environ.get("EXPECTED_AUDIT_COUNT", "92"))
    exp_patients = int(os.environ.get("EXPECTED_PATIENTS", "4"))

    try:
        sec = load_secrets()
    except Abort as e:
        rep.check("الأسرار موجودة", False, str(e))
        return rep.finish()
    rep.check("الأسرار موجودة", True, "الأسماء الثلاثة موجودة (القيم لا تُعرض)")

    # ---------------------------------------------------------------- العناوين
    rep.check("حساب الإدارة هو neondb_owner", sec.admin_user == ADMIN_USER, f"user={sec.admin_user}")
    app_ok = bool(ROLE_RE.match(sec.app_user)) and sec.app_user != sec.admin_user and sec.app_user != ADMIN_USER
    rep.check("حساب التطبيق مستقل عن المالك", app_ok, f"app_role={sec.app_user}")
    rep.check("العنوانان على المضيف نفسه", sec.host == sec.app_host, f"host_fp={sec.host_fp}")
    rep.check("العنوانان على القاعدة نفسها", sec.database == sec.app_database, f"db={sec.database}")
    rep.check("عنوان الإدارة اتصال مباشر (بلا -pooler)", "-pooler" not in sec.host)
    if "-pooler" in sec.app_host:
        rep.warn("عنوان التطبيق", "يستخدم -pooler (التوثيق يوصي باتصال مباشر)")

    try:
        load_config(hc_source(sec), for_app=False)
        rep.check("مفتاح HMAC مقبول الشكل", True, f"الطول {len(sec.hmac_key)} حرفًا (32 على الأقل)")
    except ConfigError as e:
        rep.check("مفتاح HMAC والإعدادات مقبولة", False, sec.clean(e))

    if rep.failed:
        return rep.finish()

    # ---------------------------------------------------------------- Neon: هل هذا فرع المعاينة؟
    target = None
    if allow_local_without_neon and sec.is_local and os.environ.get("REHEARSAL") == "1":
        rep.warn("Neon", "تجربة محلية: لا يوجد Neon (مسموح فقط لعنوان محلي في وضع التجربة)")
    else:
        from neon import Neon, project_id_hint
        try:
            target = Neon(os.environ.get("NEON_API_KEY", "")).locate(sec.host, project_id_hint())
            rep.check("الحوسبة تخدم فرع المعاينة", target.branch_name == exp_branch,
                      f"branch={target.branch_name} (المتوقع {exp_branch})")
            rep.check("الفرع ليس الفرع الافتراضي (الإنتاج)", not target.branch_default,
                      f"default={target.branch_default}")
            rep.check("الحوسبة قراءة وكتابة", target.endpoint_type == "read_write", target.endpoint_type)
        except Abort as e:
            rep.check("تحديد فرع Neon", False, sec.clean(e))
        if rep.failed:
            return rep.finish()

    # ---------------------------------------------------------------- القاعدة بحساب المالك (قراءة فقط)
    admin = make_engine(sec.admin_url)
    app = make_engine(sec.app_url)
    state: dict = {"app_role": sec.app_user, "host_fp": sec.host_fp,
                   "neon_project_id": target.project_id if target else None,
                   "neon_branch_id": target.branch_id if target else None}
    try:
        with admin.connect() as c:
            c.exec_driver_sql("SET TRANSACTION READ ONLY")
            me = c.execute(text("SELECT current_user")).scalar_one()
            ver = int(c.execute(text("SELECT current_setting('server_version_num')")).scalar_one())
            can_create = c.execute(text("SELECT has_schema_privilege('public','CREATE')")).scalar_one()
            role = c.execute(text(
                "SELECT rolsuper, rolcanlogin, pg_has_role(rolname, current_user, 'MEMBER') AS owner_member"
                " FROM pg_roles WHERE rolname=:r"), {"r": sec.app_user}).mappings().first()
            sessions = c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE usename=:r"),
                                 {"r": sec.app_user}).scalar_one()
        rep.check("الاتصال بحساب المالك", me == ADMIN_USER, f"current_user={me}")
        rep.check("إصدار PostgreSQL 14 أو أحدث", ver >= 140000, f"server_version_num={ver}")
        rep.check("صلاحية CREATE على المخطط public", bool(can_create))
        env = read_db_env(admin)
        rep.check("القاعدة مهيأة لبيئة demo", env == EXPECTED_DB_ENV, f"meta.env={env}")
        own = ownership_problems(admin)
        rep.check("كل الجداول والدوال يملكها neondb_owner", not own,
                  "كلها مملوكة له" if not own else "؛ ".join(own[:10]))
        rep.check("حساب التطبيق موجود", role is not None, sec.app_user)
        if role is not None:
            rep.check("حساب التطبيق بلا صلاحيات إدارية", not role["rolsuper"] and not role["owner_member"],
                      f"superuser={role['rolsuper']}, member_of_owner={role['owner_member']}")
            rep.check("حساب التطبيق يستطيع الدخول", bool(role["rolcanlogin"]))
        rep.note(f"جلسات مفتوحة لحساب التطبيق الآن: {sessions}")

        missing = missing_tables(admin)
        state["missing"] = sorted(missing)
        rep.check("المخطط يحتاج التحديث المتوقع فقط", bool(missing) and set(missing) <= UPGRADE_ITEMS,
                  "الناقص: " + (", ".join(missing) if missing else "لا شيء (القاعدة محدّثة مسبقًا)"))

        tables = table_fingerprints(admin)
        state["tables"] = tables
        n_pat = tables.get("patients", [None])[0]
        rep.check(f"عدد المرضى = {exp_patients}", n_pat == exp_patients, f"patients={n_pat}")

        r = verify_chain(admin, sec.hmac_key.encode("utf-8"))
        state.update(audit_count=r.count, last_seq=r.last_seq, last_hash=r.last_hash, audit_ok=r.ok)
        rep.check("سلسلة HMAC سليمة بهذا المفتاح", r.ok, audit_summary(r))
        rep.check(f"عدد أسطر التدقيق = {exp_audit}", r.count == exp_audit and r.last_seq == exp_audit,
                  f"count={r.count}, last_seq={r.last_seq}")
        for p in list(r.problems)[:5]:
            rep.note(f"- مشكلة في السجل: {p}")

        before = role_grants(admin, sec.app_user)
        state["grants_before"] = before
        after = set(expected_grants(admin, APP_GRANTS))
        extra = sorted(set(before) - after)
        if extra:
            rep.warn("صلاحيات ستُزال من حساب التطبيق", "غير موجودة في APP_GRANTS: " + ", ".join(extra[:15]))
        rep.note(f"صلاحيات حساب التطبيق الحالية: {len(before)}؛ بعد التحديث: {len(after)} + USAGE على التسلسل الجديد")
    except Exception as e:  # noqa: BLE001 — أي خطأ اتصال أو استعلام يوقف الفحص برسالة منقّاة
        rep.check("استعلامات حساب المالك", False, f"{type(e).__name__}: {sec.clean(e)}")
        admin.dispose(); app.dispose()
        return rep.finish()

    # ---------------------------------------------------------------- القاعدة بحساب التطبيق
    try:
        with app.connect() as c:
            c.exec_driver_sql("SET TRANSACTION READ ONLY")
            me = c.execute(text("SELECT current_user")).scalar_one()
            n = c.execute(text("SELECT count(*) FROM patients")).scalar_one()
        rep.check("الاتصال بحساب التطبيق", me == sec.app_user, f"current_user={me}")
        rep.check("حساب التطبيق يرى البيانات نفسها", n == n_pat, f"patients={n}")
    except Exception as e:  # noqa: BLE001
        rep.check("الاتصال بحساب التطبيق", False, f"{type(e).__name__}: {sec.clean(e)}")
    finally:
        admin.dispose(); app.dispose()

    rep.note(f"آخر بصمة في السجل: `{state.get('last_hash')}`")

    if mode == "recheck":
        try:
            expected = json.loads(os.environ.get("EXPECTED_STATE") or "")
        except json.JSONDecodeError:
            expected = None
        if not expected:
            rep.check("الحالة المحفوظة من الفحص الأول متاحة", False, "EXPECTED_STATE فارغ أو غير صالح")
        else:
            changed = [k for k in COMPARED_KEYS if expected.get(k) != state.get(k)]
            rep.check("لا تغيير منذ الفحص الأول والنسخة الاحتياطية", not changed,
                      "مطابق" if not changed else "تغيّر: " + ", ".join(changed))

    set_output("state", dump_state(state))
    if target:
        set_output("neon_project_id", target.project_id)
        set_output("neon_branch_id", target.branch_id)
    return rep.finish()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=("initial", "recheck"), required=True)
    p.add_argument("--rehearsal-local", action="store_true", help="للتجربة على PostgreSQL محلي فقط")
    a = p.parse_args()
    return run(a.mode, a.rehearsal_local)


if __name__ == "__main__":
    sys.exit(main())
