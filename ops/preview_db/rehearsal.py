"""تجربة كاملة للتحديث على PostgreSQL مؤقت (في CI أو محليًا)، قبل لمس قاعدة المعاينة.

تبني قاعدة بمخطط النسخة السابقة (git show <ref>:schema/postgres.sql) وبيانات تشبه المعاينة (4 مرضى و92 سطر
تدقيق موقّعة)، ثم تشغّل أدوات الـ workflow نفسها: الحالات الفاشلة (مفتاح خاطئ، حساب تطبيق = المالك، سر ناقص،
تغيّر البيانات بين الفحصين) يجب أن تتوقف، والمسار السليم يجب أن ينجح، وإعادة التشغيل لا تغير شيئًا.

    python ops/preview_db/rehearsal.py --superuser-url postgresql://postgres:pw@localhost:5432/postgres --old-ref origin/main
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from common import ROOT  # noqa: F401  (يضبط sys.path)

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from hc.audit import Actor, append  # noqa: E402
from hc.db import make_engine, normalize_url, write_tx  # noqa: E402
from hc.schema import APP_GRANTS, grant_app_role, run_sql_script  # noqa: E402

HERE = Path(__file__).resolve().parent
OWNER_PW = "rehearsal-owner-" + secrets.token_hex(8)
APP_PW = "rehearsal-app-" + secrets.token_hex(8)
OLD_GRANTS = {t: g for t, g in APP_GRANTS.items() if t not in ("public_trial_accounts", "trial_spaces",
                                                                 "trial_space_revocations")}
N_PATIENTS, N_AUDIT = 4, 92
failures: list[str] = []


def url_for(sup_url: str, user: str, pw: str, db: str) -> str:
    u = make_url(normalize_url(sup_url)).set(drivername="postgresql", username=user, password=pw, database=db)
    return u.render_as_string(hide_password=False)


def build_old_db(sup_url: str, db: str, old_sql: str, key: str, later_key: str | None = None,
                 switch_after: int = 10) -> tuple[str, str]:
    """later_key: يحاكي سلسلة بمفتاحين (السكربتات ثم التطبيق بمفتاح آخر) كما في قاعدة المصدر."""
    sup = create_engine(normalize_url(sup_url), isolation_level="AUTOCOMMIT")
    with sup.connect() as c:
        for role, pw in (("neondb_owner", OWNER_PW), ("hc_app", APP_PW)):
            if c.execute(text("SELECT 1 FROM pg_roles WHERE rolname=:r"), {"r": role}).first():
                c.exec_driver_sql(f"ALTER ROLE {role} LOGIN NOSUPERUSER PASSWORD '{pw}'")
            else:
                c.exec_driver_sql(f"CREATE ROLE {role} LOGIN NOSUPERUSER PASSWORD '{pw}'")
        c.exec_driver_sql(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        c.exec_driver_sql(f'CREATE DATABASE "{db}" OWNER neondb_owner')
    sup.dispose()
    admin_url, app_url = url_for(sup_url, "neondb_owner", OWNER_PW, db), url_for(sup_url, "hc_app", APP_PW, db)
    eng = make_engine(admin_url)
    run_sql_script(eng, old_sql)
    with eng.begin() as c:
        c.execute(text("INSERT INTO meta(key, value) VALUES ('env', 'demo')"))
        for i, role in enumerate(("registration", "doctor", "pharmacist", "nurse"), 1):
            c.execute(text("INSERT INTO users(username, password_hash, full_name, role) VALUES (:u, 'x', :f, :r)"),
                      {"u": f"user{i}", "f": f"مستخدم {i}", "r": role})
        c.execute(text("INSERT INTO allergens(name) VALUES ('حساسية-تجربة')"))
        for i in range(1, N_PATIENTS + 1):
            c.execute(text("INSERT INTO patients(mrn, full_name, age, allergy_status, created_by)"
                           " VALUES (:m, :n, 40, 'has_allergies', 1)"), {"m": f"HC-{i:04d}", "n": f"مريض {i}"})
        c.execute(text("INSERT INTO patient_allergies(patient_id, allergen_id, recorded_by) VALUES (1, 1, 1)"))
        c.execute(text("UPDATE counters SET value=:n WHERE name='patient_mrn'"), {"n": N_PATIENTS})
    with write_tx(eng) as c:
        for i in range(N_AUDIT):
            second = later_key is not None and i >= switch_after
            append(c, (later_key if second else key).encode(),
                   actor=Actor("user", user_id=1, username="user1", role="registration") if second
                   else Actor("script", operator="rehearsal"), action="rehearsal.seed",
                   outcome="success", entity_type="patient", entity_id=str(i % N_PATIENTS + 1), details={"i": i})
    grant_app_role(eng, "hc_app", OLD_GRANTS)
    eng.dispose()
    return admin_url, app_url


def run(script: list[str], env: dict, expect_ok: bool, label: str, must_contain: str | None = None,
        extra_secrets: tuple = ()) -> str:
    out_file = tempfile.NamedTemporaryFile(delete=False, suffix=".out").name
    full = {**{k: v for k, v in os.environ.items() if not k.startswith(("PREVIEW_", "HC_", "NEON_"))},
            "REHEARSAL": "1", "GITHUB_OUTPUT": out_file, "EXPECTED_AUDIT_COUNT": str(N_AUDIT),
            "EXPECTED_PATIENTS": str(N_PATIENTS), **env}
    full.pop("GITHUB_STEP_SUMMARY", None)
    p = subprocess.run([sys.executable, *script], cwd=ROOT, env=full, capture_output=True, text=True)
    # أسطر ::add-mask:: أوامر لـ GitHub تخفي القيم ولا تُعرض في السجل؛ تُستبعد من فحص التسرب ومن إعادة الطباعة
    out = "\n".join(l for l in (p.stdout + p.stderr).splitlines() if not l.startswith("::add-mask::"))
    ok = (p.returncode == 0) == expect_ok and (must_contain is None or must_contain in out)
    print(f"{'PASS' if ok else 'FAIL'}  {label}  (exit={p.returncode}, المتوقع {'نجاح' if expect_ok else 'توقف'})")
    for secret in (OWNER_PW, APP_PW, env.get("PREVIEW_AUDIT_HMAC_KEY", "@@none@@"), *extra_secrets):
        if secret in out:
            ok = False
            print(f"FAIL  {label}: ظهر سر في المخرجات")
    if os.environ.get("REHEARSAL_VERBOSE") == "1" and ok:
        print("      " + out.strip().replace("\n", "\n      "))
    if not ok:
        failures.append(label)
        print("      " + out.strip().replace("\n", "\n      ")[-3000:])
    return Path(out_file).read_text()


def state_from(outputs: str) -> str:
    for line in outputs.splitlines():
        if line.startswith("state="):
            return line[len("state="):]
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--superuser-url", required=True)
    ap.add_argument("--old-ref", default="origin/main")
    a = ap.parse_args()
    old_sql = subprocess.run(["git", "show", f"{a.old_ref}:schema/postgres.sql"], cwd=ROOT, check=True,
                             capture_output=True, text=True).stdout
    assert "trial_spaces" not in old_sql, "المرجع القديم يحوي المخطط الجديد؛ اختاري مرجعًا أقدم"

    key = secrets.token_urlsafe(36)
    pre = [str(HERE / "preflight.py"), "--rehearsal-local"]
    admin_url, app_url = build_old_db(a.superuser_url, "rehearsal_preview", old_sql, key)
    env = {"PREVIEW_ADMIN_DATABASE_URL": admin_url, "PREVIEW_APP_DATABASE_URL": app_url,
           "PREVIEW_AUDIT_HMAC_KEY": key}

    # ----- حالات يجب أن تتوقف
    run(pre + ["--mode", "initial"], {**env, "PREVIEW_AUDIT_HMAC_KEY": secrets.token_urlsafe(36)}, False,
        "مفتاح HMAC خاطئ يوقف الفحص", "الأرجح أن المفتاح ليس مفتاح هذه السلسلة")
    run(pre + ["--mode", "initial"], {**env, "PREVIEW_APP_DATABASE_URL": admin_url}, False,
        "حساب التطبيق = المالك يوقف الفحص", "حساب التطبيق مستقل عن المالك")
    run(pre + ["--mode", "initial"], {k: v for k, v in env.items() if k != "PREVIEW_AUDIT_HMAC_KEY"}, False,
        "سر ناقص يوقف الفحص", "PREVIEW_AUDIT_HMAC_KEY")
    run(pre + ["--mode", "initial"], {**env, "EXPECTED_AUDIT_COUNT": "93"}, False,
        "عدد أسطر تدقيق غير متوقع يوقف الفحص", "عدد أسطر التدقيق")
    run(pre + ["--mode", "initial"], {**env, "PREVIEW_ADMIN_DATABASE_URL": admin_url + "x"}, False,
        "عنوان إدارة لقاعدة أخرى يوقف الفحص", "العنوانان على القاعدة نفسها")

    # ----- المسار السليم
    s0 = state_from(run(pre + ["--mode", "initial"], env, True, "الفحص الأول ينجح"))
    run(pre + ["--mode", "recheck"], {**env, "EXPECTED_STATE": s0}, True, "إعادة الفحص بلا تغيير تنجح")

    # تغيّر البيانات بعد الفحص الأول (مثلًا كتابة من التطبيق قبل الموافقة) يجب أن يوقف التحديث
    eng = make_engine(admin_url)
    with write_tx(eng) as c:
        append(c, key.encode(), actor=Actor("script", operator="rehearsal"), action="rehearsal.late",
               outcome="success", details={})
    eng.dispose()
    run(pre + ["--mode", "recheck"], {**env, "EXPECTED_STATE": s0, "EXPECTED_AUDIT_COUNT": str(N_AUDIT + 1)},
        False, "تغيّر السجل بين الفحصين يوقف التحديث", "لا تغيير منذ الفحص الأول")

    # نعيد البناء لقاعدة نظيفة، ثم الدورة الكاملة: فحص ← إعادة فحص ← init_db ← تحقق
    admin_url, app_url = build_old_db(a.superuser_url, "rehearsal_preview", old_sql, key)
    env.update(PREVIEW_ADMIN_DATABASE_URL=admin_url, PREVIEW_APP_DATABASE_URL=app_url)
    s0 = state_from(run(pre + ["--mode", "initial"], env, True, "الفحص الأول (قاعدة نظيفة)"))
    run(pre + ["--mode", "recheck"], {**env, "EXPECTED_STATE": s0}, True, "إعادة الفحص قبل التحديث")
    hc_env = {"HC_ENV": "demo", "HC_DISPLAY_TZ": "Asia/Aden", "HC_DEMO_DATABASE_URL": app_url,
              "HC_DEMO_ADMIN_DATABASE_URL": admin_url, "HC_DEMO_AUDIT_HMAC_KEY": key}
    run(["scripts/init_db.py", "--app-role", "hc_app"], hc_env, True, "init_db.py ينجح", "تمت تهيئة قاعدة بيئة demo")
    run([str(HERE / "postcheck.py")], {**env, "EXPECTED_STATE": s0}, True, "التحقق بعد التحديث ينجح")
    run(["scripts/init_db.py", "--app-role", "hc_app"], hc_env, True, "إعادة init_db.py آمنة")
    run([str(HERE / "postcheck.py")], {**env, "EXPECTED_STATE": s0}, True, "التحقق بعد إعادة التشغيل ينجح")
    run(["scripts/verify_audit.py", "verify"], hc_env, True, "verify_audit.py: ok", '"ok": true')
    run(pre + ["--mode", "initial"], env, False, "بعد التحديث لا يوجد ما يُحدَّث", "القاعدة محدّثة مسبقًا")

    # ----- تشخيص HMAC على سلسلة بمفتاحين (يحاكي قاعدة المصدر): قراءة فقط ولا يغيّر الشرط الإلزامي
    key_a, key_b = secrets.token_hex(32), secrets.token_hex(32)
    admin_url, app_url = build_old_db(a.superuser_url, "rehearsal_preview", old_sql, key_a, later_key=key_b)
    menv = {"PREVIEW_ADMIN_DATABASE_URL": admin_url, "PREVIEW_APP_DATABASE_URL": app_url,
            "PREVIEW_AUDIT_HMAC_KEY": f'"{key_b}"\r\n'}   # كما لو نُسخ من سطر TOML مع علامتي التنصيص ونهاية سطر
    hide = (key_a, key_b, f'"{key_b}"')
    diag = [str(HERE / "hmac_diag.py")]
    run(diag, menv, True, "التشخيص: الشكل يكشف علامتي التنصيص و CR", "يبدأ وينتهي بعلامة تنصيص مزدوجة: نعم",
        extra_secrets=hide)
    run(diag, menv, True, "التشخيص: المفتاح كما هو لا يطابق شيئًا", "كما هو: 0/92 — —", extra_secrets=hide)
    run(diag, menv, True, "التشخيص: دون علامتي التنصيص يطابق 11–92 فقط", "دون علامتي التنصيص: 82/92 — 11–92",
        extra_secrets=hide)
    run(diag, menv, True, "التشخيص: السجلات 1–10 غير مُثبتة بلا المفتاح القديم", "unproven: 10 — 1–10",
        extra_secrets=hide)
    run(diag, {**menv, "PREVIEW_AUDIT_HMAC_KEY_LEGACY": key_a}, True, "التشخيص: المفتاح القديم يثبت 1–10",
        "unproven: 0 — —", extra_secrets=hide)
    run(pre + ["--mode", "initial"], {**menv, "PREVIEW_AUDIT_HMAC_KEY": key_b}, False,
        "الشرط الإلزامي يرفض سلسلة بمفتاحين حتى بالمفتاح الصحيح للمقطع الأخير", "سلسلة HMAC سليمة بهذا المفتاح",
        extra_secrets=hide)

    sup = create_engine(normalize_url(a.superuser_url), isolation_level="AUTOCOMMIT")
    with sup.connect() as c:
        c.exec_driver_sql('DROP DATABASE IF EXISTS "rehearsal_preview" WITH (FORCE)')
    sup.dispose()

    print(f"\n{'كل حالات التجربة نجحت' if not failures else 'فشلت حالات: ' + '؛ '.join(failures)}")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("## تجربة التحديث على PostgreSQL مؤقت\n\n"
                    + ("✅ كل الحالات نجحت (الفاشلة توقفت كما يجب، والسليمة نجحت)\n" if not failures
                       else "❌ " + "؛ ".join(failures) + "\n"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
