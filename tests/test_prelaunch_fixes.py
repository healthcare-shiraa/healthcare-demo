"""إصلاحات ما قبل النشر (مراجعة مستقلة): حد دخول الزوار، والنص الحر، وزرع المساحة، و--skip-existing.

كل اختبار يعمل على SQLite وPostgreSQL (fixture tdb) ما لم يُذكر غير ذلك.
"""
from __future__ import annotations

import os
import subprocess
import sys
import pytest
from sqlalchemy import text

from conftest import AUDIT_KEY, ROOT, TRIAL_PW, make_sqlite_db, random_secret
from hc import admin_users, auth, scenarios
from hc import administration as AD
from hc import patients as P
from hc import prescriptions as RX
from hc import review as RV
from hc.audit import verify_chain
from hc.auth import start_trial, switch_trial_role, trial_login
from hc.errors import Busy, Conflict, PermissionDenied, SetupFailed, ValidationFailed
from hc.freetext import suspicious_pattern
from hc.scenarios import start_seeded_trial
from hc.timefmt import parse_utc
from hc.trial import SYNTHETIC_NAMES

PHONE = "رقم التواصل 0501234567"
ID_SPACED = "هوية 1 234 567 890"
EMAIL = "راسلني على someone@example.com"
ARABIC_DIGITS = "الهاتف ٠٥٠١٢٣٤٥٦٧"


@pytest.fixture
def env(tdb):
    tdb.setup_cycle()
    for r, pw in TRIAL_PW.items():
        admin_users.create_trial_user(tdb.admin, operator="pytest", role=r, password=pw)
    return tdb


def _now(tdb):
    with tdb.admin.engine.connect() as c:
        return parse_utc(c.execute(text("SELECT max(occurred_at) FROM audit_log")).scalar_one())


def _sessions(tdb):
    reg, seed = start_seeded_trial(tdb.app, "registration", TRIAL_PW)
    sp = (reg.space_id, reg.space_token)
    doc, ph, nu = (trial_login(tdb.app, r, TRIAL_PW, space=sp) for r in ("doctor", "pharmacist", "nurse"))
    return reg, doc, ph, nu, seed


def _counts(tdb):
    tables = ("patients", "patient_allergies", "prescriptions", "prescription_stops", "alert_resolutions",
              "pharmacist_reviews", "administrations", "referrals", "referral_closures")
    with tdb.admin.engine.connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


# ================================================================ 1) حد الدخول التجريبي
def test_PF1_rejected_trial_logins_do_not_keep_the_limit_locked(env, monkeypatch):
    """محاولات مرفوضة متكررة (مساحة غير صالحة) لا تُحسب؛ الدخول الحقيقي يبقى متاحًا."""
    monkeypatch.setattr(auth, "TRIAL_LOGINS_PER_MINUTE", 2)
    for _ in range(6):
        with pytest.raises(PermissionDenied):
            trial_login(env.app, "doctor", TRIAL_PW, space=(999999, "رمز-غير-صحيح"))
    assert len(env.audit_rows(action="auth.trial_login", outcome="denied")) == 6
    start_trial(env.app, "doctor", TRIAL_PW)
    start_trial(env.app, "doctor", TRIAL_PW)
    with pytest.raises(Busy) as ei:      # الحد ما زال يعمل على الدخول الناجح
        start_trial(env.app, "doctor", TRIAL_PW)
    assert ei.value.code == "trial_rate_limited" and ei.value.details["last_minute"] == 2


def test_PF2_role_switches_do_not_consume_the_global_login_limit(env, monkeypatch):
    monkeypatch.setattr(auth, "TRIAL_LOGINS_PER_MINUTE", 2)
    s = start_trial(env.app, "registration", TRIAL_PW)
    for role in ("doctor", "pharmacist", "nurse", "registration", "doctor"):
        s = switch_trial_role(env.app, s, role, TRIAL_PW)
    assert len(env.audit_rows(action="auth.trial_switch", outcome="success")) == 5
    start_trial(env.app, "nurse", TRIAL_PW)          # الثاني فقط من الدخول الناجح؛ التبديلات لا تُحسب
    with pytest.raises(Busy):
        start_trial(env.app, "nurse", TRIAL_PW)


def test_PF3_switch_limit_is_per_space_and_ignores_rejected_switches(env, monkeypatch):
    monkeypatch.setattr(auth, "TRIAL_SWITCHES_PER_SPACE_PER_MINUTE", 3)
    a = start_trial(env.app, "registration", TRIAL_PW)
    b = start_trial(env.app, "registration", TRIAL_PW)
    # تبديلات مرفوضة (رمز مساحة خاطئ) لا تُحسب على المساحة A
    forged = auth.Session(user_id=a.user_id, username=a.username, role=a.role, full_name=a.full_name,
                          credential_version=a.credential_version, is_trial=True, space_id=a.space_id,
                          space_token="رمز-مزوّر")
    for _ in range(5):
        with pytest.raises(PermissionDenied):
            switch_trial_role(env.app, forged, "doctor", TRIAL_PW)
    for role in ("doctor", "pharmacist", "nurse"):
        a = switch_trial_role(env.app, a, role, TRIAL_PW)
    with pytest.raises(Busy) as ei:
        switch_trial_role(env.app, a, "doctor", TRIAL_PW)
    assert ei.value.code == "trial_switch_rate_limited"
    assert a.role == "nurse" and a.space_id                      # الجلسة الحالية لم تتأثر
    # المساحة B مستقلة تمامًا
    b = switch_trial_role(env.app, b, "doctor", TRIAL_PW)
    assert b.role == "doctor"
    # والدخول بزر جديد غير متأثر
    start_trial(env.app, "pharmacist", TRIAL_PW)


def test_PF4_switch_limit_counts_exact_space_details_only(env, monkeypatch):
    """مساحات أرقامها متشابهة نصيًا (1 و11) لا تتداخل في العدّ (مطابقة JSON كاملة لا LIKE)."""
    monkeypatch.setattr(auth, "TRIAL_SWITCHES_PER_SPACE_PER_MINUTE", 1)
    spaces = [start_trial(env.app, "registration", TRIAL_PW) for _ in range(11)]
    first, eleventh = spaces[0], spaces[10]
    assert str(eleventh.space_id).startswith(str(first.space_id))
    switch_trial_role(env.app, eleventh, "doctor", TRIAL_PW)
    assert switch_trial_role(env.app, first, "doctor", TRIAL_PW).role == "doctor"


# ================================================================ 2) النص الحر
@pytest.mark.parametrize("value,kind", [(PHONE, "long_number"), (ID_SPACED, "long_number"), (EMAIL, "email"),
                                        (ARABIC_DIGITS, "long_number"), ("هاتف (050) 123-4567", "long_number")])
def test_PF5_detector_flags_ids_phones_emails(value, kind):
    assert suspicious_pattern(value) == kind


@pytest.mark.parametrize("value", ["الجرعة 500 ملغ كل 8 ساعات", "تاريخ 2026-11-29 الساعة 14:30",
                                   "29/11/2026", "المريض في الغرفة 12 السرير 3", "", "لا يوجد"])
def test_PF6_detector_allows_ordinary_clinical_text(value):
    assert suspicious_pattern(value) is None


def _assert_rejected(tdb, fn, field, before):
    n = len(tdb.audit_rows())
    with pytest.raises(ValidationFailed) as ei:
        fn()
    assert ei.value.code == "personal_data_suspected" and ei.value.details["field"] == field
    assert _counts(tdb) == before                                   # لم يُحفظ شيء
    rows = tdb.audit_rows()[n:]
    assert rows and rows[-1]["outcome"] == "validation_error"
    for bad in ("0501234567", "someone@example.com", "٠٥٠١٢٣٤٥٦٧"):
        assert all(bad not in r["details"] for r in rows)           # النص المرفوض لا يُخزَّن في السجل


def test_PF7_every_free_text_field_rejects_personal_data_server_side(env):
    tdb = env
    reg, doc, ph, nu, _ = _sessions(tdb)
    pats = {p["full_name"]: p for p in P.list_patients(tdb.app, reg)}
    salem, layla = pats[SYNTHETIC_NAMES[1]], pats[SYNTHETIC_NAMES[0]]
    before = _counts(tdb)
    # التسجيل: سبب إزالة الحساسية
    lp = P.get_patient(tdb.app, reg, layla["id"])
    _assert_rejected(tdb, lambda: P.set_allergies(tdb.app, reg, layla["id"], expected_version=lp["row_version"],
                                                  allergy_status="none_known", removal_reason=PHONE),
                     "removal_reason", before)
    # الصيدلي: إعادة للطبيب، وملاحظة التسوية، وملاحظة الاعتماد
    rx_l = [r for r in RX.list_prescriptions(tdb.app, ph) if r["patient_id"] == layla["id"]][0]
    _assert_rejected(tdb, lambda: RV.return_to_doctor(tdb.app, ph, rx_l["id"], note=EMAIL), "note", before)
    crit = [a for a in RX.get_detail(tdb.app, ph, rx_l["id"])["alerts"] if a["severity"] == "critical"][0]
    ev = {q["id"]: (True if q["evidence"] == "confirm" else "تحقق اختباري") for q in crit["requirements"]}
    if crit["resolution_policy"] != "return_only":
        _assert_rejected(tdb, lambda: RV.resolve_alert(tdb.app, ph, crit["id"], evidence=ev, note=ARABIC_DIGITS),
                         "note", before)
        text_reqs = [q for q in crit["requirements"] if q["evidence"] != "confirm"]
        if text_reqs:
            bad = {**ev, text_reqs[0]["id"]: PHONE}
            _assert_rejected(tdb, lambda: RV.resolve_alert(tdb.app, ph, crit["id"], evidence=bad),
                             f"requirement_{text_reqs[0]['seq']}", before)
    # الطبيب: سبب الإيقاف
    _assert_rejected(tdb, lambda: RX.stop_prescription(tdb.app, doc, rx_l["id"], reason=ID_SPACED), "reason", before)
    # الممرض: سبب عدم الإعطاء، وملاحظة الإحالة، وسبب التأخير
    dose = [d for d in AD.dose_worklist(tdb.app, nu) if d["patient_id"] == salem["id"]][0]
    with tdb.admin.engine.connect() as c:
        reason = c.execute(text("SELECT id FROM not_given_reasons ORDER BY id")).scalar()
    common = dict(verified_mrn=salem["mrn"], verified_medication=True, verified_pharmacist_decision=True)
    _assert_rejected(tdb, lambda: AD.record_administration(tdb.app, nu, dose["id"], **common, outcome="not_given",
                                                           not_given_reason_id=reason, reason_text=PHONE),
                     "reason_text", before)
    _assert_rejected(tdb, lambda: AD.record_administration(tdb.app, nu, dose["id"], **common, outcome="not_given",
                                                           not_given_reason_id=reason, reason_text="سبب عام",
                                                           create_referral=True, referral_note=EMAIL),
                     "referral_note", before)
    _assert_rejected(tdb, lambda: AD.record_administration(tdb.app, nu, dose["id"], **common, outcome="given",
                                                           actual_dose=dose["planned_dose"],
                                                           administered_at=_now(tdb), late_reason=PHONE),
                     "late_reason", before)
    # الطبيب: ملاحظة إغلاق الإحالة (بعد إحالة حقيقية بنص سليم)
    res = AD.record_administration(tdb.app, nu, dose["id"], **common, outcome="not_given",
                                   not_given_reason_id=reason, reason_text="سبب عام", create_referral=True,
                                   referral_note="الجرعة المتاحة مختلفة")
    before = _counts(tdb)
    _assert_rejected(tdb, lambda: RX.close_referral(tdb.app, doc, res["referral_id"], action="no_action", note=PHONE),
                     "note", before)
    # النص السليم ما زال مقبولًا، والسلسلة سليمة
    RX.close_referral(tdb.app, doc, res["referral_id"], action="no_action", note="اطّلعت؛ يُتابَع في الجرعة التالية")
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok


def test_PF8_screening_applies_to_team_accounts_too(env):
    tdb = env
    tdb.user("reg.team", "registration")
    s = auth.login(tdb.app, "reg.team", tdb.password)
    p = P.create_patient(tdb.app, s, full_name="مريض فريق", age=40, allergy_status="none_known")
    with pytest.raises(ValidationFailed) as ei:
        P.set_allergies(tdb.app, s, p["id"], expected_version=p["row_version"], allergy_status="none_known",
                        removal_reason=EMAIL)
    assert ei.value.code == "personal_data_suspected"


def test_PF9_privacy_warning_shown_next_to_free_text_forms():
    from hc.ui import common, doctor, nurse, pharmacist, registration
    assert "لا يكتشف كل البيانات الشخصية" in common.PRIVACY_NOTE    # لا ادعاء بضمان المنع
    for mod, n in ((registration, 1), (doctor, 2), (pharmacist, 3), (nurse, 1)):
        src = open(mod.__file__, encoding="utf-8").read()
        assert src.count("privacy_note()") == n, mod.__name__


# ================================================================ 3) زرع المساحة
def _space_rows(tdb, sid):
    with tdb.admin.engine.connect() as c:
        return (c.execute(text("SELECT count(*) FROM trial_space_revocations WHERE space_id = :s"), {"s": sid}).scalar_one(),
                c.execute(text("SELECT count(*) FROM patients WHERE space_id = :s"), {"s": sid}).scalar_one())


def _last_space(tdb):
    with tdb.admin.engine.connect() as c:
        return c.execute(text("SELECT max(id) FROM trial_spaces")).scalar_one()


def test_PF10_seed_failure_midway_aborts_the_space(env, monkeypatch):
    tdb = env
    real = RX.create_prescription
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:        # الوصفة الثانية تفشل بعد حفظ المرضى والوصفة الأولى
            raise ValidationFailed("فشل مصطنع للاختبار", code="injected")
        return real(*a, **kw)

    monkeypatch.setattr(scenarios.RX, "create_prescription", flaky)
    with pytest.raises(SetupFailed) as ei:
        start_seeded_trial(tdb.app, "doctor", TRIAL_PW)
    assert ei.value.code == "trial_setup_failed" and ei.value.details["reason"] == "incomplete"
    sid = _last_space(tdb)
    revoked, patients = _space_rows(tdb, sid)
    assert revoked == 1 and patients == 4                        # ما زُرع بقي كما هو (لا حذف) لكنه مُلغى
    abort = tdb.audit_rows(action="trial.space_abort")
    assert len(abort) == 1 and abort[0]["outcome"] == "success" and abort[0]["entity_id"] == str(sid)
    assert "وصفة المريض 2" in abort[0]["details"]
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok
    # لا يراها أحد: لا زائر آخر، ولا من يملك جلسات الزرع نفسها
    other = start_trial(tdb.app, "registration", TRIAL_PW)
    assert P.list_patients(tdb.app, other) == []


def test_PF11_unexpected_exception_during_seed_aborts_too(env, monkeypatch):
    tdb = env

    def boom(*a, **kw):
        raise RuntimeError("انقطاع مصطنع")

    monkeypatch.setattr(scenarios.RV, "approve", boom)
    with pytest.raises(SetupFailed) as ei:
        start_seeded_trial(tdb.app, "nurse", TRIAL_PW)
    assert ei.value.details["reason"] == "unexpected_error"
    sid = _last_space(tdb)
    assert _space_rows(tdb, sid)[0] == 1
    assert "RuntimeError" in tdb.audit_rows(action="trial.space_abort")[0]["details"]
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok


def test_PF12_session_of_aborted_space_is_rejected(env, monkeypatch):
    """حتى لو حصل أحد على جلسة المساحة الملغاة، يرفضها الخادم."""
    tdb = env
    captured = {}
    real = scenarios.seed_space

    def spy(ctx, session, pws):
        captured["s"] = session
        out = real(ctx, session, pws)
        out.problems.append("خطوة مصطنعة: فشل")
        return out

    monkeypatch.setattr(scenarios, "seed_space", spy)
    with pytest.raises(SetupFailed):
        start_seeded_trial(tdb.app, "registration", TRIAL_PW)
    with pytest.raises(PermissionDenied) as ei:
        P.list_patients(tdb.app, captured["s"])
    assert ei.value.code == "trial_space_ended"


def test_PF13_successful_seed_returns_full_space(env):
    reg, seed = start_seeded_trial(env.app, "registration", TRIAL_PW)
    assert seed.problems == [] and len(seed.patients) == 4 and seed.block_steps
    assert len(P.list_patients(env.app, reg)) == 4
    assert env.audit_rows(action="trial.space_abort") == []


def test_PF14_seed_without_loaded_rules_is_aborted_not_partial(tdb):
    for r, pw in TRIAL_PW.items():
        admin_users.create_trial_user(tdb.admin, operator="pytest", role=r, password=pw)
    with pytest.raises(SetupFailed):
        start_seeded_trial(tdb.app, "registration", TRIAL_PW)
    assert len(tdb.audit_rows(action="trial.space_abort")) == 1


def test_PF15_ui_shows_setup_error_and_stays_on_login(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    db = make_sqlite_db(tmp_path)   # بلا قواعد محمّلة: الزرع لا يكتمل
    for role, pw in TRIAL_PW.items():
        admin_users.create_trial_user(db.admin, operator="pytest", role=role, password=pw)
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    at.secrets["HC_ENV"] = "test"
    at.secrets["HC_TEST_DATABASE_URL"] = db.app_url
    at.secrets["HC_TEST_AUDIT_HMAC_KEY"] = AUDIT_KEY.decode()
    at.secrets["HC_DISPLAY_TZ"] = "Asia/Aden"
    for role, pw in TRIAL_PW.items():
        at.secrets[f"HC_TEST_TRIAL_PW_{role.upper()}"] = pw
    at.run()
    [b for b in at.button if b.label == "جرّب كطبيب"][0].click().run()
    assert not at.exception, at.exception
    assert any("تعذّر تجهيز مساحة تجربة كاملة" in e.value for e in at.error)
    assert not [r for r in at.radio if r.label == "القسم"]        # لم تُفتح أي واجهة
    assert "session" not in at.session_state or at.session_state["session"] is None


# ================================================================ 4) --skip-existing
def _raw_user(tdb, username, role, *, trial: bool, active=True, password=None):
    from hc.auth import hash_password
    with tdb.admin.engine.begin() as c:
        uid = c.execute(text("INSERT INTO users (username, password_hash, full_name, role) VALUES (:u, :h, 'x', :r)"
                             " RETURNING id"), {"u": username, "h": hash_password(password or TRIAL_PW[role]),
                                                "r": role}).scalar_one()
        if trial:
            c.execute(text("INSERT INTO public_trial_accounts (user_id) VALUES (:i)"), {"i": uid})
    if not active:
        admin_users.deactivate_user(tdb.admin, operator="pytest", username=username)


@pytest.mark.parametrize("case,code", [
    ("not_registered", "trial_username_taken_not_trial"),
    ("role_mismatch", "trial_role_mismatch"),
    ("inactive", "trial_exists_inactive"),
    ("password_mismatch", "trial_exists_password_mismatch"),
    ("valid", "trial_exists"),
])
def test_PF16_existing_username_is_verified_before_counting_as_trial(tdb, case, code):
    if case == "not_registered":
        _raw_user(tdb, "try.dr", "doctor", trial=False)
    elif case == "role_mismatch":
        _raw_user(tdb, "try.dr", "nurse", trial=True, password=TRIAL_PW["doctor"])
    elif case == "inactive":
        _raw_user(tdb, "try.dr", "doctor", trial=True, active=False)
    elif case == "password_mismatch":
        _raw_user(tdb, "try.dr", "doctor", trial=True, password=random_secret("Other-"))
    else:
        admin_users.create_trial_user(tdb.admin, operator="pytest", role="doctor", password=TRIAL_PW["doctor"])
    with pytest.raises(Conflict) as ei:
        admin_users.create_trial_user(tdb.admin, operator="pytest", role="doctor", password=TRIAL_PW["doctor"])
    assert ei.value.code == code
    assert TRIAL_PW["doctor"] not in tdb.audit_rows()[-1]["details"]


def test_PF17_script_skip_existing_skips_only_verified_trial_accounts(tmp_path):
    db = make_sqlite_db(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
    env.update({"HC_ENV": "test", "HC_TEST_DATABASE_URL": db.app_url,
                "HC_TEST_AUDIT_HMAC_KEY": AUDIT_KEY.decode(), "HC_DISPLAY_TZ": "Asia/Aden"})

    def run(role, pw):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "manage_users.py"), "create-trial",
                               "--role", role, "--operator", "pytest", "--password-stdin", "--skip-existing"],
                              input=pw + "\n", capture_output=True, text=True, env=env, timeout=60)

    # حساب باسم تجريبي لكنه غير مسجل كتجريبي: --skip-existing لا يتخطاه
    _raw_user(db, "try.rn", "nurse", trial=False)
    r = run("nurse", TRIAL_PW["nurse"])
    assert r.returncode == 2 and "غير مسجل كحساب تجريبي" in r.stderr
    # كلمة سر مختلفة عن السر المُعطى: لا يُتخطى
    admin_users.create_trial_user(db.admin, operator="pytest", role="doctor", password=TRIAL_PW["doctor"])
    other = random_secret("Rotated-")
    r = run("doctor", other)
    assert r.returncode == 2 and other not in r.stdout + r.stderr
    # الحساب المطابق فعلًا يُتخطى بنجاح
    r = run("doctor", TRIAL_PW["doctor"])
    assert r.returncode == 0 and "موجود مسبقًا ومطابق" in r.stdout
    assert TRIAL_PW["doctor"] not in r.stdout + r.stderr


# ================================================================ 5) لا أسرار في مخرجات السكربت عند الخطأ غير المتوقع
_FAIL_TRIGGER = {
    # SQLite: دالة غير موجودة تُفشل الإدخال؛ بصمة bcrypt كانت تظهر في معاملات الاستعلام داخل التتبّع
    "sqlite": "CREATE TRIGGER pf_boom BEFORE INSERT ON users BEGIN SELECT hc_no_such_fn(NEW.password_hash); END",
    # PostgreSQL: أسوأ حالة، رسالة الخطأ نفسها تحمل البصمة
    "postgresql": """
        CREATE FUNCTION pf_boom() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION USING MESSAGE = 'boom ' || NEW.password_hash; END $$;
        CREATE TRIGGER pf_boom BEFORE INSERT ON users FOR EACH ROW EXECUTE FUNCTION pf_boom();""",
}


@pytest.mark.parametrize("command", ["create-trial", "create"])
def test_PF18_unexpected_db_error_prints_no_password_or_bcrypt_hash(tdb, tmp_path, command):
    """كما يشغّله Workflow: السر من متغير بيئة ← printf ← --password-stdin، داخل bash -euo pipefail."""
    tdb.user("existing.user", "doctor")      # بصمة حساب موجود: يجب ألا تظهر أيضًا
    with tdb.admin.engine.begin() as c:
        c.exec_driver_sql(_FAIL_TRIGGER[tdb.kind])
        hashes = [r[0] for r in c.execute(text("SELECT password_hash FROM users"))]
    secret = TRIAL_PW["nurse"] if command == "create-trial" else random_secret("Team-")
    oplog = tmp_path / "oplog.jsonl"
    env = {k: v for k, v in os.environ.items() if not k.startswith("HC_")}
    env.update({"HC_ENV": "test", "HC_TEST_DATABASE_URL": tdb.app_url, "HC_TEST_ADMIN_DATABASE_URL": tdb.admin_url,
                "HC_TEST_AUDIT_HMAC_KEY": AUDIT_KEY.decode(), "HC_DISPLAY_TZ": "Asia/Aden", "HC_OPLOG_PATH": str(oplog),
                "TPW": secret})
    args = ("create-trial --role nurse --operator pytest --password-stdin --skip-existing" if command == "create-trial"
            else "create --username new.doc --full-name x --role doctor --operator pytest --password-stdin")
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\nprintf '%s\\n' \"$TPW\" | {sys.executable} "
                                      f"scripts/manage_users.py {args}"],
                       cwd=ROOT, capture_output=True, text=True, env=env, timeout=60)
    log = oplog.read_text(encoding="utf-8") if oplog.exists() else ""
    with tdb.admin.engine.connect() as c:
        audit = [row[0] for row in c.execute(text("SELECT details FROM audit_log"))]
    everything = "\n".join([r.stdout, r.stderr, log, *audit])
    assert r.returncode == 3                                  # يفشل الـWorkflow (set -e) دون كشف تفاصيل
    assert "خطأ غير متوقع" in r.stderr and "Traceback" not in everything
    assert secret not in everything
    assert "$2b$" not in everything and not any(h in everything for h in hashes)
    assert '"error_type": "OperationFailed"' in log           # يُسجَّل نوع الخطأ فقط
    with tdb.admin.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM users WHERE username IN ('try.rn','new.doc')")).scalar_one() == 0
