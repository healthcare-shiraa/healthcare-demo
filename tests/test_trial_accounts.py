"""المرحلة 1 (التطوير): الحسابات التجريبية العامة، وحماية الدخول، وقيود الحسابات العامة.

تعديل في مرحلة العزل: الدخول التجريبي صار يتطلب مساحة، فاستُبدل trial_login بـ start_trial
(ينشئ مساحة ثم يدخل بالمسار نفسه). التأكيدات لم تتغير.

كل اختبار يعمل على SQLite وPostgreSQL (fixture tdb) ما لم يُذكر غير ذلك.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
from sqlalchemy import text

from conftest import AUDIT_KEY, DEMO_AUDIT_KEY, PASSWORD, ROOT, TRIAL_PW, make_sqlite_db, random_secret
from hc import admin_users, auth
from hc import patients as P
from hc.audit import verify_chain
from hc.auth import login, start_trial
from hc.config import load_config
from hc.errors import AuthenticationFailed, Busy, ConfigError, Conflict, PermissionDenied, ValidationFailed
from hc.schema import init_database, missing_tables
from hc.trial import LOGIN_MAX_FAILURES, SYNTHETIC_NAMES, TRIAL_USERNAMES



def _make_trials(tdb, roles=("registration", "doctor", "pharmacist", "nurse")):
    for r in roles:
        admin_users.create_trial_user(tdb.admin, operator="pytest", role=r, password=TRIAL_PW[r])


# ---------------------------------------------------------------- إنشاء الحسابات
def test_TA1_create_trial_accounts_are_separate_and_registered(tdb):
    tdb.user("dr.team", "doctor")
    _make_trials(tdb)
    with tdb.admin.engine.connect() as c:
        rows = c.execute(text("SELECT u.username, u.role FROM users u JOIN public_trial_accounts t"
                              " ON t.user_id = u.id ORDER BY u.username")).all()
    assert {(u, r) for u, r in rows} == {(v, k) for k, v in TRIAL_USERNAMES.items()}
    assert tdb.count("public_trial_accounts") == 4 and tdb.count("users") == 5  # حساب الفريق ليس تجريبيًا
    audit = tdb.audit_rows(action="admin.trial_user_create")
    assert len(audit) == 4 and all(TRIAL_PW["doctor"] not in a["details"] for a in audit)
    with pytest.raises(Conflict) as ei:
        admin_users.create_trial_user(tdb.admin, operator="pytest", role="doctor", password=TRIAL_PW["doctor"])
    assert ei.value.code == "trial_exists"


def test_TA2_team_accounts_cannot_use_reserved_trial_prefix(tdb):
    with pytest.raises(ValidationFailed) as ei:
        admin_users.create_user(tdb.admin, operator="pytest", username="try.fake", full_name="x",
                                role="doctor", password=PASSWORD)
    assert ei.value.code == "reserved_prefix"
    assert tdb.count("users") == 0


def test_TA3_trial_table_is_append_only(tdb):
    _make_trials(tdb, ("doctor",))
    for sql in ("UPDATE public_trial_accounts SET created_at = 'x'", "DELETE FROM public_trial_accounts"):
        with pytest.raises(Exception):
            with tdb.admin.engine.begin() as c:
                c.execute(text(sql))
    assert tdb.count("public_trial_accounts") == 1


def test_TA4_app_role_cannot_register_trial_accounts(tdb):
    if tdb.kind != "postgresql":
        pytest.skip("صلاحيات حساب التطبيق تُختبر على PostgreSQL")
    tdb.user("dr.team", "doctor")
    with pytest.raises(Exception, match="permission denied"):
        with tdb.app.engine.begin() as c:
            c.execute(text("INSERT INTO public_trial_accounts (user_id) SELECT id FROM users LIMIT 1"))
    assert tdb.count("public_trial_accounts") == 0


# ---------------------------------------------------------------- الدخول التجريبي
def test_TA5_trial_login_uses_real_auth_and_is_audited(tdb):
    _make_trials(tdb)
    s = start_trial(tdb.app, "doctor", TRIAL_PW)
    assert s.role == "doctor" and s.username == "try.dr" and s.is_trial
    row = tdb.audit_rows(action="auth.trial_login")[-1]
    assert row["outcome"] == "success" and '"via":"trial_button"' in row["details"]
    assert TRIAL_PW["doctor"] not in row["details"]
    # صلاحيات الخادم كما هي: الطبيب التجريبي لا يسجّل مريضًا
    with pytest.raises(PermissionDenied):
        P.create_patient(tdb.app, s, full_name=SYNTHETIC_NAMES[0], age=40, allergy_status="none_known")


def test_TA6_trial_accounts_cannot_log_in_through_the_form(tdb):
    _make_trials(tdb, ("nurse",))
    with pytest.raises(AuthenticationFailed) as ei:
        login(tdb.app, "try.rn", TRIAL_PW["nurse"])  # حتى بكلمة السر الصحيحة
    assert ei.value.code == "trial_use_button"
    assert tdb.audit_rows(action="auth.login")[-1]["outcome"] == "denied"


def test_TA7_trial_login_rejects_wrong_or_missing_configuration(tdb):
    _make_trials(tdb, ("pharmacist",))
    with pytest.raises(AuthenticationFailed) as ei:
        start_trial(tdb.app, "pharmacist", {"pharmacist": random_secret("Wrong-")})
    assert ei.value.code == "trial_unavailable" and ei.value.details["reason"] == "password_mismatch"
    with pytest.raises(AuthenticationFailed) as ei:
        start_trial(tdb.app, "nurse", TRIAL_PW)  # كلمة السر مضبوطة لكن الحساب لم يُنشأ
    assert ei.value.details["reason"] == "missing"
    with pytest.raises(ValidationFailed) as ei:
        start_trial(tdb.app, "admin", TRIAL_PW)  # دور غير موجود
    assert ei.value.code == "trial_not_configured"
    with pytest.raises(ValidationFailed):
        start_trial(tdb.app, "pharmacist", {})  # لا كلمة سر في الإعدادات


def test_TA8_trial_login_refuses_account_not_registered_as_trial(tdb):
    # حساب باسم محجوز أُدخل يدويًا خارج create-trial (غير مسجل في public_trial_accounts) لا يُقبل
    from hc.auth import hash_password
    with tdb.admin.engine.begin() as c:
        c.execute(text("INSERT INTO users (username, password_hash, full_name, role) VALUES ('try.dr', :h, 'x', 'doctor')"),
                  {"h": hash_password(TRIAL_PW["doctor"])})
    with pytest.raises(AuthenticationFailed) as ei:
        start_trial(tdb.app, "doctor", TRIAL_PW)
    assert ei.value.details["reason"] == "not_registered_as_trial"


def test_TA9_deactivated_trial_account_and_its_open_sessions_stop_working(tdb):
    _make_trials(tdb, ("registration",))
    s = start_trial(tdb.app, "registration", TRIAL_PW)
    admin_users.deactivate_user(tdb.admin, operator="pytest", username="try.reg")
    with pytest.raises(PermissionDenied):
        P.list_patients(tdb.app, s)
    with pytest.raises(AuthenticationFailed) as ei:
        start_trial(tdb.app, "registration", TRIAL_PW)
    assert ei.value.details["reason"] == "inactive"


def test_TA10_trial_login_global_rate_limit(tdb, monkeypatch):
    _make_trials(tdb, ("doctor",))
    monkeypatch.setattr(auth, "TRIAL_LOGINS_PER_MINUTE", 2)
    start_trial(tdb.app, "doctor", TRIAL_PW)
    start_trial(tdb.app, "doctor", TRIAL_PW)
    with pytest.raises(Busy) as ei:
        start_trial(tdb.app, "doctor", TRIAL_PW)
    assert ei.value.code == "trial_rate_limited"


# ---------------------------------------------------------------- حماية محاولات الدخول
def test_TA11_lockout_after_repeated_failures(tdb, monkeypatch):
    tdb.user("ph.team", "pharmacist")
    tdb.user("rn.team", "nurse")
    for _ in range(LOGIN_MAX_FAILURES):
        with pytest.raises(AuthenticationFailed):
            login(tdb.app, "ph.team", random_secret("Wrong-"))
    # المحاولة التالية تُرفض حتى بكلمة السر الصحيحة، دون فحصها
    for _ in range(3):
        with pytest.raises(AuthenticationFailed) as ei:
            login(tdb.app, "ph.team", tdb.password)
        assert ei.value.code == "too_many_attempts"
    # الرفض أثناء القفل يُسجَّل بإجراء مستقل ولا يمدد القفل
    assert len(tdb.audit_rows(action="auth.login_locked")) == 3
    assert len(tdb.audit_rows(action="auth.login", outcome="denied")) == LOGIN_MAX_FAILURES
    # حساب آخر لا يتأثر
    assert login(tdb.app, "rn.team", tdb.password).role == "nurse"
    # بعد انقضاء المهلة يعود الدخول (نحاكي انقضاءها بمهلة صفرية)
    monkeypatch.setattr(auth, "LOGIN_WINDOW_MINUTES", 0)
    assert login(tdb.app, "ph.team", tdb.password).role == "pharmacist"
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok


def test_TA12_failures_below_threshold_do_not_lock(tdb):
    tdb.user("dr.team", "doctor")
    for _ in range(LOGIN_MAX_FAILURES - 1):
        with pytest.raises(AuthenticationFailed):
            login(tdb.app, "dr.team", random_secret("Wrong-"))
    assert login(tdb.app, "dr.team", tdb.password).role == "doctor"


# ---------------------------------------------------------------- قيود الحسابات العامة
def test_TA13_trial_registration_must_use_synthetic_names(tdb):
    _make_trials(tdb, ("registration",))
    s = start_trial(tdb.app, "registration", TRIAL_PW)
    with pytest.raises(PermissionDenied) as ei:
        P.create_patient(tdb.app, s, full_name="اسم حر يكتبه الزائر", age=40, allergy_status="none_known")
    assert ei.value.code == "trial_synthetic_name_required"
    assert tdb.count("patients") == 0
    p = P.create_patient(tdb.app, s, full_name=SYNTHETIC_NAMES[2], age=40, allergy_status="none_known")
    with pytest.raises(PermissionDenied):
        P.update_patient(tdb.app, s, p["id"], expected_version=p["row_version"], full_name="اسم حر", age=41)
    # تعديل العمر مع الاسم نفسه مسموح، والتبديل إلى اسم آخر من القائمة مسموح
    p2 = P.update_patient(tdb.app, s, p["id"], expected_version=p["row_version"], full_name=p["full_name"], age=41)
    P.update_patient(tdb.app, s, p["id"], expected_version=p2["row_version"], full_name=SYNTHETIC_NAMES[3], age=41)
    denied = [r for r in tdb.audit_rows(action="patient.create") if r["outcome"] == "denied"]
    assert len(denied) == 1


def test_TA14_team_registration_keeps_free_text_names(tdb):
    s = tdb.session("reg.team", "registration")
    p = P.create_patient(tdb.app, s, full_name="مريض الفريق", age=50, allergy_status="none_known")
    assert p["full_name"] == "مريض الفريق"


# ---------------------------------------------------------------- الإعدادات
BASE = {"HC_ENV": "demo", "HC_DEMO_DATABASE_URL": "postgresql://u@h/db",
        "HC_DEMO_AUDIT_HMAC_KEY": DEMO_AUDIT_KEY.decode(), "HC_DISPLAY_TZ": "Asia/Aden"}


def test_TA15_config_reads_trial_passwords_and_hides_them(password_registered_as_known):
    value = random_secret("Cfg-")
    cfg = load_config({**BASE, "HC_DEMO_TRIAL_PW_DOCTOR": value})
    assert cfg.trial_passwords == {"doctor": value}
    assert value not in repr(cfg)
    assert load_config(BASE).trial_passwords == {}
    with pytest.raises(ConfigError):
        load_config({**BASE, "HC_DEMO_TRIAL_PW_NURSE": "short"})
    with pytest.raises(ConfigError):  # قيمة من ثوابت الاختبار المنشورة مرفوضة في demo
        load_config({**BASE, "HC_DEMO_TRIAL_PW_NURSE": PASSWORD})
    # متغيرات بيئة أخرى لا تُقرأ
    assert load_config({**BASE, "HC_DEV_TRIAL_PW_NURSE": random_secret("Cfg-")}).trial_passwords == {}


# ---------------------------------------------------------------- تحديث المخطط على قاعدة فيها بيانات
def test_TA16_reinit_on_existing_database_is_safe(tdb):
    s = tdb.session("reg.team", "registration")
    P.create_patient(tdb.app, s, full_name="قبل التحديث", age=30, allergy_status="none_known")
    _make_trials(tdb, ("doctor",))
    before = {t: tdb.count(t) for t in ("users", "patients", "audit_log", "public_trial_accounts")}
    init_database(tdb.admin.engine, tdb.admin.env, app_role="hc_app" if tdb.kind == "postgresql" else None)
    after = {t: tdb.count(t) for t in before}
    assert before == after
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok
    assert start_trial(tdb.app, "doctor", TRIAL_PW).is_trial  # حساب التطبيق ما زال يعمل بصلاحياته


def test_TA17_missing_tables_detected(tmp_path):
    db = make_sqlite_db(tmp_path)
    assert missing_tables(db.admin.engine) == []
    with db.admin.engine.begin() as c:
        c.execute(text("DROP TABLE public_trial_accounts"))
    assert missing_tables(db.admin.engine) == ["public_trial_accounts"]


# ---------------------------------------------------------------- السكربت
def test_TA18_create_trial_script_skip_existing(tmp_path):
    db = make_sqlite_db(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
    env.update({"HC_ENV": "test", "HC_TEST_DATABASE_URL": db.app_url,
                "HC_TEST_AUDIT_HMAC_KEY": AUDIT_KEY.decode(), "HC_DISPLAY_TZ": "Asia/Aden"})

    def run(*extra):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "manage_users.py"), "create-trial",
                               "--role", "nurse", "--operator", "داليا", "--password-stdin", *extra],
                              input=TRIAL_PW["nurse"] + "\n", capture_output=True, text=True, env=env, timeout=60)
    r1 = run()
    assert r1.returncode == 0, r1.stderr
    assert TRIAL_PW["nurse"] not in r1.stdout + r1.stderr
    assert run().returncode == 2                    # بلا --skip-existing: مرفوض
    r3 = run("--skip-existing")
    assert r3.returncode == 0 and "موجود مسبقًا" in r3.stdout
    assert db.count("public_trial_accounts") == 1
