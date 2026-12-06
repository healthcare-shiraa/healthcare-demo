"""بناء قاعدة المعاينة الجديدة (healthcare-preview-v2 / healthcare) بسلسلة تدقيق جديدة موقّعة بالمفتاح K.

    python ops/preview_db/v2_migrate.py --check-only   (قراءة فقط على القاعدتين: الشروط الإلزامية)
    python ops/preview_db/v2_migrate.py                (الشروط نفسها، ثم الكتابة في القاعدة الجديدة فقط، ثم التحقق)

الكتابة (في القاعدة الجديدة وحدها، وكل خطوة سطر تدقيق موقّع بالمفتاح K):
  1. init_database (المخطط الكامل وصلاحيات حساب التطبيق)
  2. سطر البداية audit.chain_genesis (seq=1): يربط بالسلسلة القديمة دون أن يدّعي صحتها
  3. القواعد والإعدادات التوضيحية (load_ruleset و set_policy، كما في load_demo_illustrative.py)
  4. حسابات الفريق من المصدر مع password_hash كما هو (admin.user_import لكل حساب؛ البصمة لا تدخل السجل)
لا يُنقل: سجل التدقيق القديم، المريض، أي نشاط، حسابات try.*، جداول التجربة.
المصدر يُقرأ بمعاملات READ ONLY فقط، وتُقارن بصمات كل جداوله قبل الكتابة وبعدها.

إعادة التشغيل بعد نجاح الكتابة أو فشلها مرفوضة (القاعدة لم تعد فارغة): التراجع حذف الفرع v2 وإعادة إنشائه.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

from common import ADMIN_USER, Abort, Report, expected_grants, role_grants, set_output, table_fingerprints
from v2 import (DEMO_TABLES, EMPTY_TABLES, GENESIS_ACTION, IMPORT_ACTION, SOURCE_BRANCH, USER_COLS, V2_BRANCH,
                V2_DATABASE, audit_actions, chain_ok, demo_content, env_int, fk_orphans, hc_env_for, key_fingerprint,
                load_both, public_tables, read_only, source_audit_state, source_engine, source_users, target_secret_checks,
                target_users, users_digest)

from sqlalchemy import text  # noqa: E402

from hc.audit import GENESIS_HASH, Actor, ActionResult, Ctx, run_action  # noqa: E402
from hc.config import load_config  # noqa: E402
from hc.db import check_db_env, make_engine, read_db_env  # noqa: E402
from hc.errors import ConfigError  # noqa: E402
from hc.reference import set_policy  # noqa: E402
from hc.rules import load_ruleset  # noqa: E402
from hc.schema import APP_GRANTS, init_database, missing_tables  # noqa: E402
from common import ROOT  # noqa: E402

OPERATOR = "preview-v2-migration"


# ------------------------------------------------------------------ الشروط (قراءة فقط)
def checks(rep: Report, src, dst, local: bool) -> dict | None:
    exp_db = os.environ.get("EXPECTED_V2_DATABASE", V2_DATABASE)
    target_secret_checks(rep, src, dst, exp_db)
    try:
        cfg = load_config(hc_env_for(dst), for_app=False)
        rep.check("إعدادات المشروع تقبل المفتاح والعناوين", cfg.env == "demo" and cfg.allow_illustrative)
    except ConfigError as e:
        rep.check("إعدادات المشروع تقبل المفتاح والعناوين", False, dst.clean(e))
    try:
        exp_src_audit = env_int("EXPECTED_SOURCE_AUDIT_COUNT")
    except Abort as e:
        rep.check("القيم المتوقعة محددة", False, str(e))
        return None
    # عدد الحسابات يُحدد بعد أول فحص: إن لم يُحدد يفشل شرطه ويُعرض العدد الفعلي للمراجعة
    exp_users = int(os.environ["EXPECTED_USERS"]) if (os.environ.get("EXPECTED_USERS") or "").strip().isdigit() else None
    if rep.failed:
        return None

    state: dict = {"source_host_fp": src.host_fp, "target_host_fp": dst.host_fp, "app_role": dst.app_user}
    # ---------------- Neon: المصدر فرع المعاينة، والهدف ابنه المباشر الجديد
    if local and os.environ.get("REHEARSAL") == "1" and src.is_local and dst.is_local:
        rep.warn("Neon", "تجربة محلية: لا يوجد Neon (مسموح فقط لعناوين محلية في وضع التجربة)")
    else:
        from neon import Neon, project_id_hint
        try:
            neon = Neon(os.environ.get("NEON_API_KEY", ""))
            s = neon.locate(src.host, project_id_hint())
            d = neon.locate(dst.host, project_id_hint())
            rep.check("المصدر فرع المعاينة الحالي وليس الافتراضي",
                      s.branch_name == SOURCE_BRANCH and not s.branch_default, f"branch={s.branch_name}")
            db = neon.branch(d.project_id, d.branch_id)
            rep.check(f"الهدف فرع {V2_BRANCH} وليس الافتراضي", d.branch_name == V2_BRANCH and not d.branch_default,
                      f"branch={d.branch_name}")
            rep.check("الهدف ابن مباشر لفرع المعاينة (لا الإنتاج)",
                      d.project_id == s.project_id and db.get("parent_id") == s.branch_id,
                      f"parent={db.get('parent_id')}")
            rep.check("حوسبة الهدف قراءة وكتابة", d.endpoint_type == "read_write", d.endpoint_type)
            state.update(neon_project_id=d.project_id, source_branch_id=s.branch_id, target_branch_id=d.branch_id)
        except Abort as e:
            rep.check("تحديد فرعي Neon", False, dst.clean(e))
        if rep.failed:
            return None

    s_eng, d_eng, a_eng = source_engine(src.admin_url), make_engine(dst.admin_url), make_engine(dst.app_url)
    try:
        # ---------------- المصدر (قراءة فقط)
        with s_eng.connect() as c:
            read_only(c)
            me = c.execute(text("SELECT current_user")).scalar_one()
        rep.check("المصدر: الاتصال بحساب المالك (قراءة فقط)", me == ADMIN_USER, f"current_user={me}")
        rep.check("المصدر: مهيأ لبيئة demo", read_db_env(s_eng) == "demo")
        sa = source_audit_state(s_eng)
        rep.check(f"المصدر: سجل التدقيق {exp_src_audit} سطرًا (يبقى في الأرشيف كما هو)",
                  sa["count"] == exp_src_audit and sa["last_seq"] == exp_src_audit, f"count={sa['count']}")
        users = source_users(s_eng)
        rep.check(f"المصدر: حسابات الفريق المنقولة = {exp_users if exp_users is not None else 'EXPECTED_USERS غير محدد'}"
                  " (دون try.*)", len(users) == exp_users,
                  f"{len(users)}؛ الأدوار: " + ", ".join(f"{r}={n}" for r, n in sorted(Counter(u["role"] for u in users).items()))
                  + f"؛ غير نشطة: {sum(not u['is_active'] for u in users)}")
        state.update(source_audit=sa, source_tables=table_fingerprints(s_eng),
                     source_demo=demo_content(s_eng), users_digest=users_digest(users), users_count=len(users))

        # ---------------- الهدف (قراءة فقط)
        with d_eng.connect() as c:
            read_only(c)
            me = c.execute(text("SELECT current_user")).scalar_one()
            dbname = c.execute(text("SELECT current_database()")).scalar_one()
            ver = int(c.execute(text("SELECT current_setting('server_version_num')")).scalar_one())
            can_create = c.execute(text("SELECT has_schema_privilege('public','CREATE')")).scalar_one()
            role = c.execute(text(
                "SELECT rolsuper, rolcanlogin, pg_has_role(rolname, current_user, 'MEMBER') AS owner_member"
                " FROM pg_roles WHERE rolname=:r"), {"r": dst.app_user}).mappings().first()
        rep.check("الهدف: الاتصال بحساب المالك", me == ADMIN_USER, f"current_user={me}")
        rep.check(f"الهدف: القاعدة «{os.environ.get('EXPECTED_V2_DATABASE', V2_DATABASE)}»",
                  dbname == os.environ.get("EXPECTED_V2_DATABASE", V2_DATABASE), f"db={dbname}")
        rep.check("الهدف: PostgreSQL 14 أو أحدث", ver >= 140000, f"server_version_num={ver}")
        rep.check("الهدف: صلاحية CREATE على public", bool(can_create))
        tables = public_tables(d_eng)
        rep.check("الهدف: قاعدة فارغة تمامًا (لا جداول)", not tables,
                  "فارغة" if not tables else f"{len(tables)} جدولًا موجودًا؛ لا يُكتب فوق قاعدة غير فارغة")
        rep.check("الهدف: حساب التطبيق موجود", role is not None, dst.app_user)
        if role is not None:
            rep.check("الهدف: حساب التطبيق بلا صلاحيات إدارية", not role["rolsuper"] and not role["owner_member"],
                      f"superuser={role['rolsuper']}, member_of_owner={role['owner_member']}")
            rep.check("الهدف: حساب التطبيق يستطيع الدخول", bool(role["rolcanlogin"]))
        with a_eng.connect() as c:
            read_only(c)
            me = c.execute(text("SELECT current_user")).scalar_one()
        rep.check("الهدف: الاتصال بحساب التطبيق (بكلمة السر الجديدة)", me == dst.app_user, f"current_user={me}")
    except Exception as e:  # noqa: BLE001
        rep.check("الاستعلامات", False, f"{type(e).__name__}: {dst.clean(e)}")
    finally:
        s_eng.dispose(); d_eng.dispose(); a_eng.dispose()
    return None if rep.failed else state


# ------------------------------------------------------------------ الكتابة (القاعدة الجديدة فقط)
def migrate(rep: Report, src, dst, state: dict) -> dict:
    cfg = load_config(hc_env_for(dst), for_app=False)
    eng = make_engine(dst.admin_url)
    ctx = Ctx(engine=eng, hmac_key=cfg.audit_hmac_key, env=cfg.env, allow_illustrative=cfg.allow_illustrative)
    script = Actor(type="script", operator=OPERATOR, username="v2_migrate")
    done = Counter()
    try:
        init_database(eng, "demo", app_role=dst.app_user)
        check_db_env(eng, "demo")
        with eng.connect() as c:
            n = c.execute(text("SELECT count(*) FROM audit_log")).scalar_one()
        if n:
            raise Abort(f"سجل التدقيق في القاعدة الجديدة ليس فارغًا بعد التهيئة ({n})")
        rep.check("1. المخطط الكامل وصلاحيات حساب التطبيق", True)

        sa = state["source_audit"]
        details = {
            "chain": "new", "key_fingerprint": key_fingerprint(dst.hmac_key),
            "key_fingerprint_method": "HMAC-SHA256(key, 'hc-audit-key-fingerprint-v1')",
            "predecessor": {
                "neon_branch": SOURCE_BRANCH, "neon_branch_id": state.get("source_branch_id"),
                "database": src.database, "count": sa["count"], "last_seq": sa["last_seq"],
                "last_entry_hash": sa["last_hash"],
                "proof_status": f"seq 11-{sa['last_seq']}: verified with a previous key (not K); "
                                "seq 1-10: unverified (signing key unavailable)",
                "diagnostic_run": os.environ.get("SOURCE_DIAGNOSTIC_RUN", ""),
                "handling": "archived unchanged in the source branch; not imported, not re-signed",
            },
            "imported": ["illustrative ruleset and policies (reloaded from repository files)",
                         "team accounts with existing password hashes"],
            "not_imported": ["audit_log", "patients and all clinical activity", "trial accounts and spaces"],
            "github_run": os.environ.get("GITHUB_RUN_ID", "local"),
        }

        def genesis(conn) -> ActionResult:
            return ActionResult(entity_type="audit_log", entity_id="1", details=details)
        run_action(ctx, script, GENESIS_ACTION, genesis)
        rows = audit_actions(eng)
        rep.check("2. سطر البداية (seq=1) موقّع بالمفتاح K",
                  len(rows) == 1 and rows[0]["action"] == GENESIS_ACTION and rows[0]["prev_hash"] == GENESIS_HASH)
        done[GENESIS_ACTION] += 1

        rules = json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8"))
        s = load_ruleset(ctx, rules, operator=OPERATOR)
        done["admin.ruleset_load"] += 1
        pol = json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8"))
        for k, v in pol.items():
            if not k.startswith("_"):
                set_policy(ctx, operator=OPERATOR, key=k, value=str(v), synthetic=True)
                done["admin.policy_set"] += 1
        rep.check("3. القواعد والإعدادات التوضيحية", True,
                  f"مجموعة قواعد {s['ruleset_version_id']} ({len(s['loaded'])} قاعدة)، {done['admin.policy_set']} إعدادات")

        s_eng = source_engine(src.admin_url)
        try:
            users = source_users(s_eng)
        finally:
            s_eng.dispose()
        if users_digest(users) != state["users_digest"]:
            raise Abort("حسابات المصدر تغيّرت منذ الفحص؛ توقف قبل النقل")
        for u in users:
            def imp(conn, u=u) -> ActionResult:
                uid = conn.execute(text(
                    f"INSERT INTO users ({', '.join(USER_COLS)}) VALUES ({', '.join(':' + c for c in USER_COLS)})"
                    " RETURNING id"), {c: u[c] for c in USER_COLS}).scalar_one()
                return ActionResult(value=uid, entity_type="user", entity_id=str(uid), details={
                    "username": u["username"], "role": u["role"], "is_active": u["is_active"],
                    "credential_version": u["credential_version"], "deactivated_at": u["deactivated_at"],
                    "source": {"neon_branch": SOURCE_BRANCH, "user_id": u["id"], "created_at": u["created_at"]},
                    "password_hash": "copied unchanged; not recorded here"})
            run_action(ctx, script, IMPORT_ACTION, imp)
            done[IMPORT_ACTION] += 1
        rep.check("4. حسابات الفريق مع password_hash كما هو", True, f"{done[IMPORT_ACTION]} حسابًا")
    except Exception as e:  # noqa: BLE001
        rep.check("الكتابة في القاعدة الجديدة", False,
                  f"{type(e).__name__}: {dst.clean(e) if isinstance(e, Abort) else 'التفاصيل محجوبة'}"
                  " — التراجع: حذف الفرع v2 وإعادة إنشائه (المصدر لم يُكتب فيه شيء)")
    finally:
        eng.dispose()
    return dict(done)


# ------------------------------------------------------------------ التحقق بعد الكتابة (قراءة فقط)
def verify(rep: Report, src, dst, state: dict, done: dict) -> None:
    d_eng, s_eng = make_engine(dst.admin_url), source_engine(src.admin_url)
    try:
        r = chain_ok(d_eng, dst.hmac_key)
        expected = sum(done.values())
        rep.check("السلسلة الجديدة كلها مثبتة بالمفتاح K وحده", r.ok and r.count == expected,
                  f"ok={r.ok} count={r.count} (المتوقع {expected}) problems={len(r.problems)}")
        rows = audit_actions(d_eng)
        acts = Counter(x["action"] for x in rows)
        rep.check("أسطر السلسلة هي خطوات النقل فقط وكلها ناجحة",
                  acts == Counter(done) and all(x["outcome"] == "success" for x in rows)
                  and all(x["actor_type"] == "script" for x in rows),
                  ", ".join(f"{k}={v}" for k, v in sorted(acts.items())))
        rep.check("سطر البداية هو الأول ويبدأ من GENESIS",
                  bool(rows) and rows[0]["action"] == GENESIS_ACTION and rows[0]["seq"] == 1
                  and rows[0]["prev_hash"] == GENESIS_HASH)
        leaked = [x["seq"] for x in rows if any(u_hash and u_hash in x["details"] for u_hash in
                                                 (u["password_hash"] for u in target_users(d_eng)))]
        rep.check("لا password_hash في أي سطر تدقيق", not leaked, ", ".join(map(str, leaked)) or "لا شيء")

        tu = target_users(d_eng)
        rep.check("الحسابات مطابقة للمصدر (بما فيها password_hash، مقارنة في الذاكرة)",
                  users_digest(tu) == state["users_digest"] and len(tu) == state["users_count"],
                  f"{len(tu)} حسابًا")
        dc = demo_content(d_eng)
        diff = [t for t in DEMO_TABLES if dc.get(t) != state["source_demo"].get(t)]
        rep.check("بيانات العرض (القواعد والأدوية والإعدادات) مطابقة للمصدر، بما فيها المعرّفات والعلاقات",
                  not diff, "مطابقة" if not diff else "تختلف: " + ", ".join(
                      f"{t} ({state['source_demo'].get(t, [None])[0]}→{dc.get(t, [None])[0]})" for t in diff))
        with d_eng.connect() as c:
            read_only(c)
            nonempty = {t: c.execute(text(f'SELECT count(*) FROM "{t}"')).scalar_one() for t in EMPTY_TABLES}
            mrn = c.execute(text("SELECT value FROM counters WHERE name='patient_mrn'")).scalar_one()
        nonempty = {t: n for t, n in nonempty.items() if n}
        rep.check("لا مرضى ولا نشاط ولا حسابات تجريبية في القاعدة الجديدة", not nonempty and mrn == 0,
                  "فارغة، وعداد MRN=0" if not nonempty else ", ".join(f"{t}={n}" for t, n in nonempty.items()))
        orph = fk_orphans(d_eng)
        rep.check("لا علاقات مكسورة (كل المفاتيح الأجنبية)", not orph, "؛ ".join(orph) or "سليمة")
        want, have = expected_grants(d_eng, APP_GRANTS), role_grants(d_eng, dst.app_user)
        rep.check("صلاحيات حساب التطبيق مطابقة لـ APP_GRANTS", want == have,
                  "مطابقة" if want == have else f"ناقص {sorted(set(want) - set(have))[:8]} زائد {sorted(set(have) - set(want))[:8]}")
        app_cfg = load_config({k: v for k, v in hc_env_for(dst).items() if k != "HC_DEMO_ADMIN_DATABASE_URL"})
        a_eng = make_engine(app_cfg.database_url)
        try:
            check_db_env(a_eng, "demo")
            miss = missing_tables(a_eng)
            rep.check("بدء التطبيق بحساب التطبيق: لا جداول ناقصة", not miss, ", ".join(miss) or "لا شيء ناقص")
        finally:
            a_eng.dispose()

        # المصدر لم يتغير: سجله وبصمة كل جداوله
        rep.check("المصدر: سجل التدقيق لم يتغير", source_audit_state(s_eng) == state["source_audit"],
                  f"count={state['source_audit']['count']}")
        now = table_fingerprints(s_eng)
        changed = sorted(t for t in set(now) | set(state["source_tables"]) if now.get(t) != state["source_tables"].get(t))
        rep.check("المصدر: محتوى كل الجداول لم يتغير", not changed, "مطابق" if not changed else ", ".join(changed))
        set_output("migration_last_seq", str(r.last_seq))
        rep.note(f"آخر سطر كتبه النقل: seq={r.last_seq}. أي سطر بعده يكتبه التطبيق.")
    except Exception as e:  # noqa: BLE001
        rep.check("التحقق بعد النقل", False, f"{type(e).__name__}: {dst.clean(e)}")
    finally:
        d_eng.dispose(); s_eng.dispose()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--check-only", action="store_true")
    p.add_argument("--rehearsal-local", action="store_true", help="للتجربة على PostgreSQL محلي فقط")
    a = p.parse_args()
    rep = Report("القاعدة الجديدة: الشروط" if a.check_only else "القاعدة الجديدة: الشروط ثم النقل ثم التحقق")
    both = load_both(rep)
    if both is None:
        return rep.finish()
    src, dst = both
    state = checks(rep, src, dst, a.rehearsal_local)
    if state is None or a.check_only:
        if state is not None:
            set_output("users_count", str(state["users_count"]))
        return rep.finish()
    done = migrate(rep, src, dst, state)
    if rep.failed:
        return rep.finish()
    verify(rep, src, dst, state, done)
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())
