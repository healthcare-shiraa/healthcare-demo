"""تجربة كاملة للقاعدة الجديدة (v2) قبل لمس Neon: Neon وهمي في الذاكرة، و PostgreSQL مؤقت (في CI أو محليًا).

    python ops/preview_db/v2_rehearsal.py --superuser-url postgresql://postgres@127.0.0.1:5432/postgres --old-ref origin/main

أ) أوامر Neon (plan/create/verify) على API وهمي: الكتابات الثلاث فقط وبالترتيب، ولا شيء على الإنتاج، والرفض الصحيح.
ب) النقل على قاعدة مصدر تشبه المعاينة (مخطط main القديم، سلسلة بمفتاحين A ثم B، مريض، حساب try.*):
   الحالات التي يجب أن تتوقف، والمسار السليم، ورفض إعادة التشغيل، والتحقق بعد دخول من التطبيق بالمفتاح K
   وبصيغة خاطئة له. وفي كل حالة: لا يظهر أي سر أو password_hash في المخرجات.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from common import ROOT, table_fingerprints  # noqa: F401  (يضبط sys.path)

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from hc.audit import Actor, Ctx, append  # noqa: E402
from hc.db import make_engine, normalize_url, write_tx  # noqa: E402
from hc.schema import APP_GRANTS, grant_app_role, run_sql_script  # noqa: E402

HERE = Path(__file__).resolve().parent
OWNER_PW = "rh-owner-" + secrets.token_hex(8)
APP_PW_OLD = "rh-app-old-" + secrets.token_hex(8)
APP_PW_NEW = "rh-app-new-" + secrets.token_hex(8)
USER_PW = "Rh-user-" + secrets.token_hex(8)
OLD_GRANTS = {t: g for t, g in APP_GRANTS.items()
              if t not in ("public_trial_accounts", "trial_spaces", "trial_space_revocations")}
N_AUDIT = 92
failures: list[str] = []
SECRETS_TO_HIDE: list[str] = [OWNER_PW, APP_PW_OLD, APP_PW_NEW, USER_PW]


def result(ok: bool, label: str, out: str = "") -> None:
    for s in SECRETS_TO_HIDE:
        if s and s in out:
            ok = False
            print(f"FAIL  {label}: ظهر سر في المخرجات")
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        failures.append(label)
        if out:
            print("      " + out.strip().replace("\n", "\n      ")[-3000:])


# ====================================================================== أ) Neon وهمي
class FakeNeon:
    """API وهمي يكفي لأوامر v2_neon.py. يسجل كل طلب كتابة."""

    def __init__(self, preview_default=False, v2_exists=False):
        self.writes: list[tuple[str, str, dict]] = []
        self.secret_pw = "fake-neon-pw-" + secrets.token_hex(6)
        SECRETS_TO_HIDE.append(self.secret_pw)
        self.branches = {
            "br-prod": {"id": "br-prod", "name": "production", "default": True, "parent_id": None},
            "br-prev": {"id": "br-prev", "name": "healthcare-preview", "default": preview_default,
                        "parent_id": "br-prod"},
        }
        self.endpoints = [{"id": "ep-prev", "host": "ep-prev.example.invalid", "branch_id": "br-prev",
                           "type": "read_write"},
                          {"id": "ep-prod", "host": "ep-prod.example.invalid", "branch_id": "br-prod",
                           "type": "read_write"}]
        self.dbs: dict[str, list] = {"br-prev": [{"name": "neondb", "owner_name": "neondb_owner"}]}
        if v2_exists:
            self.branches["br-v2"] = {"id": "br-v2", "name": "healthcare-preview-v2", "default": False,
                                      "parent_id": v2_exists if isinstance(v2_exists, str) else "br-prev"}
            self.endpoints.append({"id": "ep-v2", "host": "ep-v2.example.invalid", "branch_id": "br-v2",
                                   "type": "read_write"})
        self.n = 0

    def __call__(self, req, timeout=30):
        method, path = req.get_method(), urlparse(req.full_url).path.replace("/api/v2", "")
        body = json.loads(req.data) if req.data else {}
        if method not in ("GET", "POST"):
            raise AssertionError(f"طلب غير متوقع: {method} {path}")
        resp: dict
        if method == "POST":
            self.writes.append((method, path, body))
        if path == "/projects" and method == "GET":
            resp = {"projects": [{"id": "proj-1"}]}
        elif path == "/users/me/organizations":
            resp = {"organizations": []}
        elif path == "/projects/proj-1/endpoints":
            resp = {"endpoints": self.endpoints}
        elif path == "/projects/proj-1/branches" and method == "GET":
            resp = {"branches": list(self.branches.values())}
        elif path == "/projects/proj-1/branches" and method == "POST":
            self.n += 1
            bid = f"br-new{self.n}"
            b = {"id": bid, "name": body["branch"]["name"], "parent_id": body["branch"]["parent_id"],
                 "default": False, "created_at": "2026-12-06T00:00:00Z"}
            self.branches[bid] = b
            self.dbs[bid] = [{"name": "neondb", "owner_name": "neondb_owner"}]
            resp = {"branch": b, "operations": [{"id": f"op-{bid}"}]}
            if body.get("endpoints"):
                self.endpoints.append({"id": f"ep-{bid}", "host": f"ep-{bid}.x", "branch_id": bid,
                                       "type": body["endpoints"][0]["type"]})
                resp["connection_uris"] = [{"connection_uri": f"postgresql://neondb_owner:{self.secret_pw}@h/neondb",
                                            "connection_parameters": {"password": self.secret_pw}}]
        elif path.startswith("/projects/proj-1/operations/"):
            resp = {"operation": {"status": "finished", "action": "x"}}
        elif path.endswith("/databases") and method == "POST":
            bid = path.split("/")[4]
            self.dbs.setdefault(bid, []).append(dict(body["database"]))
            resp = {"database": body["database"], "operations": [{"id": "op-db"}]}
        elif path.endswith("/databases"):
            resp = {"databases": self.dbs.get(path.split("/")[4], [])}
        elif path.startswith("/projects/proj-1/branches/"):
            resp = {"branch": self.branches[path.split("/")[4]]}
        else:
            raise AssertionError(f"مسار غير متوقع: {method} {path}")
        return contextlib.closing(io.BytesIO(json.dumps(resp).encode()))


def neon_case(label: str, cmd: str, fake: FakeNeon, expect_ok: bool, must: str, env_extra: dict | None = None):
    import v2_neon
    env = {"PREVIEW_ADMIN_DATABASE_URL": f"postgresql://neondb_owner:{OWNER_PW}@ep-prev.example.invalid/neondb",
           "PREVIEW_APP_DATABASE_URL": f"postgresql://hc_app:{APP_PW_OLD}@ep-prev.example.invalid/neondb",
           "PREVIEW_AUDIT_HMAC_KEY": "k" * 40, "NEON_API_KEY": "fake-api-key-" + secrets.token_hex(4),
           **(env_extra or {})}
    SECRETS_TO_HIDE.append(env["NEON_API_KEY"])
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = v2_neon.main(cmd, opener=fake)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    out = buf.getvalue()
    result((rc == 0) == expect_ok and must in out, label, out)
    return out


def migrate_neon_case(label: str, fake: FakeNeon, src_host: str, dst_host: str, expect: str, must_pass: bool):
    """شروط Neon في v2_migrate.py (الهدف فرع v2 ابن المعاينة، لا الإنتاج) على API وهمي.
    لا اتصال بأي قاعدة: العناوين وهمية، والفحص يتوقف عند أول اتصال."""
    import neon as neon_mod
    import v2_migrate
    from common import Report
    from v2 import load_both
    key = secrets.token_urlsafe(48)
    SECRETS_TO_HIDE.append(key)
    env = {"PREVIEW_ADMIN_DATABASE_URL": f"postgresql://neondb_owner:{OWNER_PW}@{src_host}/neondb",
           "PREVIEW_APP_DATABASE_URL": f"postgresql://hc_app:{APP_PW_OLD}@{src_host}/neondb",
           "PREVIEW_AUDIT_HMAC_KEY": "k" * 40,
           "PREVIEW_V2_ADMIN_DATABASE_URL": f"postgresql://neondb_owner:{OWNER_PW}@{dst_host}/healthcare",
           "PREVIEW_V2_APP_DATABASE_URL": f"postgresql://hc_app:{APP_PW_NEW}@{dst_host}/healthcare",
           "PREVIEW_V2_AUDIT_HMAC_KEY": key, "NEON_API_KEY": "fake", "EXPECTED_SOURCE_AUDIT_COUNT": "92",
           "EXPECTED_USERS": "5", "EXPECTED_V2_DATABASE": "healthcare"}
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    real = neon_mod.Neon
    neon_mod.Neon = lambda api_key, opener=None: real(api_key, opener=fake)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rep = Report("t")
            src, dst = load_both(rep)
            v2_migrate.checks(rep, src, dst, local=False)
    finally:
        neon_mod.Neon = real
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    out = buf.getvalue()
    hit = [r for r in rep.rows if expect in r[1]]
    ok = bool(hit) and all((r[0] == "✅") == must_pass for r in hit) and not fake.writes
    result(ok, label, out)


def neon_tests() -> None:
    f = FakeNeon()
    neon_case("Neon plan: قراءة فقط ولا كتابة", "plan", f, True, "لا يوجد فرع باسم healthcare-preview-v2")
    result(not f.writes, "Neon plan: صفر طلبات كتابة")
    neon_case("Neon create: ينجح", "create", f, True, "القاعدة «healthcare» موجودة ومالكها neondb_owner")
    paths = [(p, b) for _, p, b in f.writes]
    ok = (len(paths) == 3
          and paths[0][0] == "/projects/proj-1/branches" and paths[0][1]["branch"]["parent_id"] == "br-prev"
          and "endpoints" not in paths[0][1] and paths[0][1]["branch"]["name"].startswith("backup-healthcare-preview-")
          and paths[1][1]["branch"] == {"parent_id": "br-prev", "name": "healthcare-preview-v2"}
          and paths[1][1]["endpoints"] == [{"type": "read_write"}]
          and paths[2][0].endswith("/databases") and paths[2][1]["database"] == {"name": "healthcare",
                                                                                  "owner_name": "neondb_owner"})
    result(ok, "Neon create: ثلاث كتابات فقط وبالترتيب (نسخة احتياطية ← فرع v2 ابن المعاينة ← قاعدة healthcare)",
           json.dumps(paths, ensure_ascii=False))
    result(all("br-prod" not in json.dumps(b) for _, _, b in f.writes), "Neon create: لا شيء على فرع الإنتاج")
    neon_case("Neon verify بعد الإنشاء", "verify", f, True, "ابن مباشر لفرع المعاينة")
    n = len(f.writes)
    neon_case("Neon create مرة ثانية يتوقف (الفرع موجود)", "create", f, False, "توقف دون تغيير")
    result(len(f.writes) == n, "Neon create مرة ثانية: صفر كتابات")

    f = FakeNeon(preview_default=True)
    neon_case("Neon: مصدر هو الفرع الافتراضي يوقف كل شيء", "create", f, False, "وليس الافتراضي")
    result(not f.writes, "Neon: الفرع الافتراضي ← صفر كتابات")
    f = FakeNeon()
    neon_case("Neon: معرّف فرع المعاينة غير المؤكد يوقف", "create", f, False, "المعرّف المؤكد",
              {"EXPECTED_SOURCE_BRANCH_ID": "br-other"})
    result(not f.writes, "Neon: معرّف غير مؤكد ← صفر كتابات")
    f = FakeNeon()
    neon_case("Neon: عنوان المصدر على حوسبة الإنتاج يوقف", "create", f, False, "وليس الافتراضي",
              {"PREVIEW_ADMIN_DATABASE_URL": f"postgresql://neondb_owner:{OWNER_PW}@ep-prod.example.invalid/neondb"})
    result(not f.writes, "Neon: الإنتاج ← صفر كتابات")

    prev, v2h, prod = "ep-prev.example.invalid", "ep-v2.example.invalid", "ep-prod.example.invalid"
    migrate_neon_case("النقل: هدف v2 ابن المعاينة يجتاز شروط Neon", FakeNeon(v2_exists=True), prev, v2h,
                      "ابن مباشر لفرع المعاينة", True)
    migrate_neon_case("النقل: هدف على حوسبة الإنتاج يُرفض", FakeNeon(v2_exists=True), prev, prod,
                      "الهدف فرع healthcare-preview-v2", False)
    migrate_neon_case("النقل: هدف على حوسبة المعاينة القديمة يُرفض", FakeNeon(v2_exists=True), prev, prev.replace("ep-prev", "ep-prev"),
                      "القاعدة الجديدة على حوسبة غير حوسبة المصدر", False)
    migrate_neon_case("النقل: فرع v2 ابن الإنتاج (لا المعاينة) يُرفض", FakeNeon(v2_exists="br-prod"), prev, v2h,
                      "ابن مباشر لفرع المعاينة", False)
    migrate_neon_case("النقل: مصدر على حوسبة الإنتاج يُرفض", FakeNeon(v2_exists=True), prod, v2h,
                      "المصدر فرع المعاينة الحالي", False)


# ====================================================================== ب) النقل على PostgreSQL مؤقت
def url_for(sup_url: str, user: str, pw: str, db: str, host: str) -> str:
    u = make_url(normalize_url(sup_url)).set(drivername="postgresql", username=user, password=pw, database=db,
                                             host=host)
    return u.render_as_string(hide_password=False)


def sup_exec(sup_url: str, *sql: str) -> None:
    sup = create_engine(normalize_url(sup_url), isolation_level="AUTOCOMMIT")
    with sup.connect() as c:
        for s in sql:
            c.exec_driver_sql(s)
    sup.dispose()


def ensure_roles(sup_url: str, app_pw: str) -> None:
    sup = create_engine(normalize_url(sup_url), isolation_level="AUTOCOMMIT")
    with sup.connect() as c:
        for role, pw in (("neondb_owner", OWNER_PW), ("hc_app", app_pw)):
            verb = "ALTER" if c.execute(text("SELECT 1 FROM pg_roles WHERE rolname=:r"), {"r": role}).first() else "CREATE"
            c.exec_driver_sql(f"{verb} ROLE {role} LOGIN NOSUPERUSER PASSWORD '{pw}'")
    sup.dispose()


def build_source(sup_url: str, db: str, old_sql: str, key_a: str, key_b: str) -> str:
    """قاعدة تشبه healthcare-preview: مخطط main، قواعد وإعدادات وحسابات بالمفتاح A، ثم نشاط التطبيق بالمفتاح B."""
    from hc import admin_users
    from hc.reference import set_policy
    from hc.rules import load_ruleset
    ensure_roles(sup_url, APP_PW_OLD)
    sup_exec(sup_url, f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)', f'CREATE DATABASE "{db}" OWNER neondb_owner')
    admin_url = url_for(sup_url, "neondb_owner", OWNER_PW, db, "localhost")
    eng = make_engine(admin_url)
    run_sql_script(eng, old_sql)
    with eng.begin() as c:
        c.execute(text("INSERT INTO meta(key, value) VALUES ('env', 'demo')"))
    ctx = Ctx(engine=eng, hmac_key=key_a.encode(), env="demo", allow_illustrative=True)
    load_ruleset(ctx, json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8")), operator="rh")
    for k, v in json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8")).items():
        if not k.startswith("_"):
            set_policy(ctx, operator="rh", key=k, value=str(v), synthetic=True)
    for name, role in (("reg.demo", "registration"), ("dr.demo", "doctor"), ("ph.demo", "pharmacist"),
                       ("rn.demo", "nurse"), ("old.staff", "nurse")):
        admin_users.create_user(ctx, operator="rh", username=name, full_name=f"حساب {name}", role=role,
                                password=USER_PW)
    admin_users.deactivate_user(ctx, operator="rh", username="old.staff")
    with eng.begin() as c:
        # حساب تجريبي عام (لا يُنقل) ومريض (لا يُنقل)
        c.execute(text("INSERT INTO users(username, password_hash, full_name, role) VALUES ('try.dr', 'x', 'تجربة', 'doctor')"))
        c.execute(text("INSERT INTO patients(mrn, full_name, age, allergy_status, created_by)"
                       " VALUES ('HC-0001', 'مريض تجربة', 40, 'none_known', 1)"))
        c.execute(text("UPDATE counters SET value=1 WHERE name='patient_mrn'"))
        n = c.execute(text("SELECT count(*) FROM audit_log")).scalar_one()
    with write_tx(eng) as c:
        for i in range(N_AUDIT - n):
            append(c, key_b.encode(), actor=Actor("anonymous"), action="auth.login", outcome="denied",
                   details={"i": i})
    grant_app_role(eng, "hc_app", OLD_GRANTS)
    with eng.connect() as c:
        for (h,) in c.execute(text("SELECT password_hash FROM users WHERE password_hash <> 'x'"
                                   " UNION ALL SELECT entry_hash FROM audit_log")):
            SECRETS_TO_HIDE.append(h)   # لا password_hash ولا قيمة توقيع في أي مخرج
    eng.dispose()
    return admin_url


def build_target(sup_url: str, db: str, dirty: bool = False) -> tuple[str, str]:
    sup_exec(sup_url, f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)', f'CREATE DATABASE "{db}" OWNER neondb_owner')
    admin_url = url_for(sup_url, "neondb_owner", OWNER_PW, db, "127.0.0.1")
    if dirty:
        eng = make_engine(admin_url)
        with eng.begin() as c:
            c.exec_driver_sql("CREATE TABLE leftover (id int)")
        eng.dispose()
    return admin_url, url_for(sup_url, "hc_app", APP_PW_NEW, db, "127.0.0.1")


def run(script: str, env: dict, expect_ok: bool, label: str, must: str | None = None, args=()) -> str:
    out_file = tempfile.NamedTemporaryFile(delete=False, suffix=".out").name
    full = {**{k: v for k, v in os.environ.items() if not k.startswith(("PREVIEW_", "HC_", "NEON_", "EXPECTED_"))},
            "REHEARSAL": "1", "GITHUB_OUTPUT": out_file, **env}
    full.pop("GITHUB_STEP_SUMMARY", None)
    p = subprocess.run([sys.executable, str(HERE / script), *args], cwd=ROOT, env=full, capture_output=True, text=True)
    out = "\n".join(l for l in (p.stdout + p.stderr).splitlines() if not l.startswith("::add-mask::"))
    ok = (p.returncode == 0) == expect_ok and (must is None or must in out)
    result(ok, f"{label}  (exit={p.returncode})", out)
    if os.environ.get("REHEARSAL_VERBOSE") == "1" and ok:
        print("      " + out.strip().replace("\n", "\n      "))
    return Path(out_file).read_text()


def output(outputs: str, name: str) -> str:
    return next((l.split("=", 1)[1] for l in outputs.splitlines() if l.startswith(name + "=")), "")


def migration_tests(sup_url: str, old_sql: str) -> None:
    key_a, key_b, key_k = secrets.token_hex(32), secrets.token_hex(32), secrets.token_urlsafe(48)
    SECRETS_TO_HIDE.extend([key_a, key_b, key_k])
    from v2 import key_fingerprint
    SECRETS_TO_HIDE.append(key_fingerprint(key_k))
    src_admin = build_source(sup_url, "rh_v2_source", old_sql, key_a, key_b)
    src_app = url_for(sup_url, "hc_app", APP_PW_OLD, "rh_v2_source", "localhost")
    src_eng = make_engine(src_admin)
    fp_before = table_fingerprints(src_eng)
    from v2 import source_engine
    ro = source_engine(src_admin)
    try:
        with ro.begin() as c:
            c.execute(text("INSERT INTO counters(name, value) VALUES ('rh_probe', 1)"))
        result(False, "اتصال المصدر يرفض أي كتابة")
    except Exception as e:  # noqa: BLE001
        result("read-only" in str(e), "اتصال المصدر يرفض أي كتابة (read-only على مستوى الجلسة)")
    finally:
        ro.dispose()
    ensure_roles(sup_url, APP_PW_NEW)   # كلمة سر hc_app «غُيّرت» في الفرع الجديد
    dst_admin, dst_app = build_target(sup_url, "rh_v2_target")
    base = {"PREVIEW_ADMIN_DATABASE_URL": src_admin, "PREVIEW_APP_DATABASE_URL": src_app,
            "PREVIEW_AUDIT_HMAC_KEY": f'"{key_b}"',
            "PREVIEW_V2_ADMIN_DATABASE_URL": dst_admin, "PREVIEW_V2_APP_DATABASE_URL": dst_app,
            "PREVIEW_V2_AUDIT_HMAC_KEY": key_k, "EXPECTED_V2_DATABASE": "rh_v2_target",
            "EXPECTED_SOURCE_AUDIT_COUNT": str(N_AUDIT), "EXPECTED_USERS": "5"}
    chk = ["--check-only", "--rehearsal-local"]
    mig = ["--rehearsal-local"]

    # ----- حالات يجب أن تتوقف قبل أي كتابة
    run("v2_migrate.py", {**base, "PREVIEW_V2_AUDIT_HMAC_KEY": f'"{key_k}"'}, False,
        "المفتاح K بين علامتي تنصيص يُرفض", "علامة تنصيص", chk)
    run("v2_migrate.py", {**base, "PREVIEW_V2_AUDIT_HMAC_KEY": key_k + "\n"}, False,
        "المفتاح K مع نهاية سطر يُرفض", "نهاية سطر", chk)
    run("v2_migrate.py", {**base, "PREVIEW_V2_AUDIT_HMAC_KEY": f"HC_DEMO_AUDIT_HMAC_KEY={key_k}"}, False,
        "سطر TOML كامل بدل القيمة يُرفض", "سطر TOML", chk)
    run("v2_migrate.py", {**base, "PREVIEW_V2_APP_DATABASE_URL": dst_app.replace(APP_PW_NEW, APP_PW_OLD)}, False,
        "كلمة سر hc_app غير مغيّرة يُرفض", "غُيّرت", chk)
    run("v2_migrate.py", {**base, "PREVIEW_V2_ADMIN_DATABASE_URL": src_admin,
                          "PREVIEW_V2_APP_DATABASE_URL": src_app.replace(APP_PW_OLD, APP_PW_NEW)}, False,
        "الهدف = قاعدة المصدر يُرفض", "ليست قاعدة المصدر", chk)
    run("v2_migrate.py", {**base, "EXPECTED_V2_DATABASE": "healthcare"}, False,
        "اسم القاعدة الجديدة غير المتوقع يُرفض", "على القاعدة «healthcare»", chk)
    run("v2_migrate.py", {**base, "EXPECTED_USERS": "4"}, False,
        "عدد حسابات غير المتوقع يُرفض", "حسابات الفريق المنقولة = 4", chk)
    run("v2_migrate.py", {**base, "EXPECTED_USERS": ""}, False,
        "EXPECTED_USERS غير محدد: يفشل ويعرض العدد الفعلي للمراجعة", "غير محدد (دون try.*) — 5؛", chk)
    run("v2_migrate.py", {**base, "EXPECTED_SOURCE_AUDIT_COUNT": "93"}, False,
        "عدد سطور المصدر غير المتوقع يُرفض", "سجل التدقيق 93", chk)
    run("v2_migrate.py", {k: v for k, v in base.items() if k != "PREVIEW_V2_AUDIT_HMAC_KEY"}, False,
        "سر ناقص يُرفض", "PREVIEW_V2_AUDIT_HMAC_KEY", chk)
    d_admin, d_app = build_target(sup_url, "rh_v2_dirty", dirty=True)
    run("v2_migrate.py", {**base, "PREVIEW_V2_ADMIN_DATABASE_URL": d_admin, "PREVIEW_V2_APP_DATABASE_URL": d_app,
                          "EXPECTED_V2_DATABASE": "rh_v2_dirty"}, False,
        "قاعدة هدف غير فارغة تُرفض (بلا كتابة)", "لا يُكتب فوق قاعدة غير فارغة", mig)
    sup_exec(sup_url, 'DROP DATABASE IF EXISTS "rh_v2_dirty" WITH (FORCE)')

    # ----- المسار السليم
    run("v2_migrate.py", base, True, "الشروط (قراءة فقط) تنجح", "قاعدة فارغة تمامًا", chk)
    dst_eng = make_engine(dst_admin)
    with dst_eng.connect() as c:
        n_tables = c.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname='public'")).scalar_one()
    result(n_tables == 0, "الشروط لم تكتب شيئًا في الهدف")
    out = run("v2_migrate.py", base, True, "النقل ينجح وكل التحقق بعده ناجح",
              "السلسلة الجديدة كلها مثبتة بالمفتاح K وحده", mig)
    last = output(out, "migration_last_seq")
    result(last == str(1 + 1 + 4 + 5), f"عدد سطور النقل = 11 (بداية + قواعد + 4 إعدادات + 5 حسابات): {last}")
    from hc.audit import verify_chain
    r = verify_chain(dst_eng, key_k.encode())
    result(r.ok and r.count == 11, "تحقق مستقل: السلسلة الجديدة مثبتة بالمفتاح K")
    result(not verify_chain(dst_eng, f'"{key_k}"'.encode()).ok, "تحقق مستقل: K بين علامتي تنصيص لا يثبتها")
    with dst_eng.connect() as c:
        g = json.loads(c.execute(text("SELECT details FROM audit_log WHERE seq=1")).scalar_one())
        users = c.execute(text("SELECT username, is_active FROM users ORDER BY id")).all()
        pats = c.execute(text("SELECT count(*) FROM patients")).scalar_one()
    src_last = make_engine(src_admin).connect().execute(
        text("SELECT entry_hash FROM audit_log WHERE seq=92")).scalar_one()
    result(g["predecessor"]["last_seq"] == 92 and g["predecessor"]["last_entry_hash"] == src_last
           and "unverified" in g["predecessor"]["proof_status"],
           "سطر البداية يربط بآخر سطر في السلسلة القديمة ويصرّح بأن 1–10 غير مثبتة")
    result([u[0] for u in users] == ["reg.demo", "dr.demo", "ph.demo", "rn.demo", "old.staff"]
           and users[-1][1] is False and pats == 0,
           "الحسابات الخمسة نُقلت (والموقوف بقي موقوفًا)، ولا try.* ولا مرضى")
    result(table_fingerprints(src_eng) == fp_before, "تحقق مستقل: المصدر لم يتغير إطلاقًا")

    # الحساب المنقول يدخل بكلمة سره القديمة (password_hash نُقل كما هو)، والتطبيق يوقّع بالمفتاح K
    from hc.auth import login
    run("v2_migrate.py", base, False, "إعادة تشغيل النقل تُرفض ولا تغيّر شيئًا", "لا يُكتب فوق قاعدة غير فارغة", mig)
    result(verify_chain(dst_eng, key_k.encode()).count == 11, "بعد الرفض: السلسلة كما هي (11 سطرًا)")
    pc = {**base, "MIGRATION_LAST_SEQ": last}
    run("v2_postcheck.py", pc, False, "التحقق بعد الربط يفشل قبل أي دخول من التطبيق", "التطبيق كتب سطرًا")
    app_eng = make_engine(dst_app)
    login(Ctx(engine=app_eng, hmac_key=key_k.encode(), env="demo"), "dr.demo", USER_PW)
    run("v2_postcheck.py", pc, True, "دخول من التطبيق بكلمة السر القديمة، موقّع بالمفتاح K: التحقق ينجح",
        "أسطر التطبيق موقّعة بالمفتاح K")
    login(Ctx(engine=app_eng, hmac_key=f'"{key_k}"'.encode(), env="demo"), "dr.demo", USER_PW)
    run("v2_postcheck.py", pc, False, "تطبيق يقرأ K بصيغة مختلفة يُكشف فورًا", "السلسلة كلها مثبتة بالمفتاح K وحده")
    app_eng.dispose(); dst_eng.dispose(); src_eng.dispose()

    # ----- بيانات عرض في المصدر تختلف عن ملفات المستودع: يُكشف الفرق (والهدف يُحذف كما في التراجع)
    from hc.reference import set_policy
    s_eng = make_engine(src_admin)
    set_policy(Ctx(engine=s_eng, hmac_key=key_b.encode(), env="demo", allow_illustrative=True), operator="rh",
               key="dose_window_minutes", value="90", synthetic=True)
    s_eng.dispose()
    dst_admin, dst_app = build_target(sup_url, "rh_v2_target")
    run("v2_migrate.py", {**base, "EXPECTED_SOURCE_AUDIT_COUNT": str(N_AUDIT + 1)}, False,
        "بيانات عرض مختلفة في المصدر تُكشف بعد النقل", "تختلف: policy_settings", mig)
    sup_exec(sup_url, 'DROP DATABASE IF EXISTS "rh_v2_target" WITH (FORCE)',
             'DROP DATABASE IF EXISTS "rh_v2_source" WITH (FORCE)')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--superuser-url", required=True)
    ap.add_argument("--old-ref", default="origin/main")
    a = ap.parse_args()
    old_sql = subprocess.run(["git", "show", f"{a.old_ref}:schema/postgres.sql"], cwd=ROOT, check=True,
                             capture_output=True, text=True).stdout
    assert "trial_spaces" not in old_sql, "المرجع القديم يحوي المخطط الجديد؛ اختاري مرجعًا أقدم"
    print("— أ) أوامر Neon على API وهمي")
    neon_tests()
    print("— ب) النقل على PostgreSQL مؤقت")
    migration_tests(a.superuser_url, old_sql)
    print(f"\n{'كل حالات تجربة v2 نجحت' if not failures else 'فشلت حالات: ' + '؛ '.join(failures)}")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("## تجربة القاعدة الجديدة (v2)\n\n" + ("✅ كل الحالات نجحت\n" if not failures
                                                          else "❌ " + "؛ ".join(failures) + "\n"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
