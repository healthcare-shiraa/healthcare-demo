"""عزل مساحات الزوار — يُفرض في الخادم. كل اختبار على SQLite وPostgreSQL.

- منع الوصول بين مساحتين لكل دالة من دوال الخادم التي تستقبل جلسة (21 دالة)، مع التأكد أن شيئًا لم يتغير.
- العزل بين الفريق والزوار في الاتجاهين.
- الرمز: الخاطئ أو الغائب أو المنتهي أو المُلغى يُرفض، و«إنهاء التجربة» يلغيه فورًا.
- الدورة الكاملة بتبديل الأدوار الأربعة داخل مساحة واحدة، مع سلامة سلسلة السجل.
- تحديث المخطط من النسخة المنشورة حاليًا (HEAD) إلى هذه النسخة على قاعدة فيها بيانات.
"""
from __future__ import annotations

import dataclasses
import inspect
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import text

from conftest import ROOT, TRIAL_PW
from hc import admin_users, administration as AD, auth
from hc import patients as P
from hc import prescriptions as RX
from hc import review as RV
from hc.audit import verify_chain
from hc.auth import end_trial, login, start_trial, switch_trial_role, trial_login
from hc.db import db_now
from hc.errors import NotFound, PermissionDenied
from hc.scenarios import seed_space
from hc.scope import OutOfScope
from hc.timefmt import parse_utc
from hc.trial import SYNTHETIC_NAMES



class Space:
    """جلسات الأدوار الأربعة داخل مساحة واحدة (كما يفعل زر تبديل الدور)."""

    def __init__(self, tdb, seed=True):
        self.tdb = tdb
        self.reg = start_trial(tdb.app, "registration", TRIAL_PW)
        self.seed = seed_space(tdb.app, self.reg, TRIAL_PW) if seed else None
        sp = (self.reg.space_id, self.reg.space_token)
        self.doc, self.ph, self.nu = (trial_login(tdb.app, r, TRIAL_PW, space=sp)
                                      for r in ("doctor", "pharmacist", "nurse"))
        self.id = self.reg.space_id


@pytest.fixture
def env(tdb):
    tdb.setup_cycle()
    for r, pw in TRIAL_PW.items():
        admin_users.create_trial_user(tdb.admin, operator="pytest", role=r, password=pw)
    return tdb


def _now(tdb):
    with tdb.admin.engine.connect() as c:
        return parse_utc(db_now(c))


def _evidence(alert):
    return {q["id"]: (True if q["evidence"] == "confirm" else "تحقق اختباري") for q in alert["requirements"]}


def _snapshot(tdb):
    tables = ("patients", "patient_allergies", "prescriptions", "prescription_stops", "alerts", "alert_resolutions",
              "alert_acknowledgments", "pharmacist_reviews", "scheduled_doses", "administrations", "referrals",
              "referral_closures")
    with tdb.admin.engine.connect() as c:
        out = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}
        out["rx_status"] = [tuple(r) for r in c.execute(text("SELECT id, status FROM prescriptions ORDER BY id"))]
        out["patients_v"] = [tuple(r) for r in c.execute(text(
            "SELECT id, full_name, age, allergy_status, row_version, space_id FROM patients ORDER BY id"))]
    return out


def _space_b_ids(tdb, b: Space) -> dict:
    """معرّفات كل نوع من بيانات المساحة B (مع إحالة مفتوحة وتنبيه حرج وجرعة)."""
    pats = P.list_patients(tdb.app, b.reg)
    rxs = RX.list_prescriptions(tdb.app, b.doc)
    awaiting = [r for r in rxs if r["status"] == "awaiting_pharmacist"][0]
    alert = RX.get_detail(tdb.app, b.ph, awaiting["id"])["alerts"][0]
    doses = AD.dose_worklist(tdb.app, b.nu)
    dose = doses[0]
    reason = tdb.ref()["test-other"] if "test-other" in tdb.ref() else None
    with tdb.admin.engine.connect() as c:
        reason = reason or c.execute(text("SELECT id FROM not_given_reasons WHERE requires_text = :f ORDER BY id"),
                                     {"f": False}).scalar()
    res = AD.record_administration(tdb.app, b.nu, dose["id"], verified_mrn=dose["mrn"], verified_medication=True,
                                   verified_pharmacist_decision=True, outcome="not_given",
                                   not_given_reason_id=reason, reason_text="سبب اختباري", create_referral=True)
    second_dose = [d for d in RX.get_detail(tdb.app, b.nu, dose["prescription_id"])["doses"] if d["id"] != dose["id"]]
    return {"patient": [p["id"] for p in pats], "rx_awaiting": awaiting["id"], "rx_approved": dose["prescription_id"],
            "alert": alert["id"], "dose": (second_dose[0]["id"] if second_dose else dose["id"]),
            "referral": res["referral_id"], "mrn": pats[0]["mrn"]}


# ---------------------------------------------------------------- منع الوصول بين مساحتين
COVERED = {
    "patients": {"create_patient", "update_patient", "set_allergies", "list_patients", "get_patient",
                 "allergy_history", "list_allergens"},
    "prescriptions": {"create_prescription", "stop_prescription", "list_prescriptions", "get_detail",
                      "rx_audit_trail", "list_referrals", "close_referral"},
    "review": {"resolve_alert", "acknowledge_alert", "recheck", "approve", "return_to_doctor"},
    "administration": {"record_administration", "dose_worklist", "dose_context"},
}


def test_IS0_inventory_every_session_function_is_covered():
    """يفشل إذا أُضيفت دالة خادم جديدة تستقبل جلسة دون أن يغطيها اختبار العزل."""
    mods = {"patients": P, "prescriptions": RX, "review": RV, "administration": AD}
    for name, mod in mods.items():
        found = {n for n, f in inspect.getmembers(mod, inspect.isfunction)
                 if f.__module__ == mod.__name__ and not n.startswith("_")
                 and list(inspect.signature(f).parameters)[:2] == ["ctx", "session"]}
        assert found == COVERED[name], f"{name}: غير مغطاة {found - COVERED[name]}"


def test_IS1_space_A_cannot_read_or_change_space_B(env):
    tdb = env
    a, b = Space(tdb), Space(tdb)
    ids = _space_b_ids(tdb, b)
    before = _snapshot(tdb)
    app = tdb.app
    start = _now(tdb).replace(second=0, microsecond=0) + timedelta(minutes=1)
    ref = tdb.ref()
    attempts = [
        lambda: P.update_patient(app, a.reg, ids["patient"][0], expected_version=1, full_name=SYNTHETIC_NAMES[5], age=50),
        lambda: P.set_allergies(app, a.reg, ids["patient"][0], expected_version=1, allergy_status="none_known",
                                allergen_ids=[], removal_reason="محاولة"),
        lambda: P.get_patient(app, a.reg, ids["patient"][0]),
        lambda: P.allergy_history(app, a.reg, ids["patient"][0]),
        lambda: RX.create_prescription(app, a.doc, patient_id=ids["patient"][0], medication_id=ref["دواء-اختبار-ب"],
                                       dose="10", frequency_id=ref["test-q8h"], start_at=start, duration_days=1),
        lambda: RX.stop_prescription(app, a.doc, ids["rx_approved"], reason="محاولة"),  # الحساب نفسه try.dr هو الواصف!
        lambda: RX.get_detail(app, a.doc, ids["rx_awaiting"]),
        lambda: RX.rx_audit_trail(app, a.doc, ids["rx_awaiting"]),
        lambda: RX.close_referral(app, a.doc, ids["referral"], action="no_action", note="محاولة"),
        lambda: RV.resolve_alert(app, a.ph, ids["alert"], evidence={}),
        lambda: RV.acknowledge_alert(app, a.ph, ids["alert"]),
        lambda: RV.recheck(app, a.ph, ids["rx_awaiting"]),
        lambda: RV.approve(app, a.ph, ids["rx_awaiting"]),
        lambda: RV.return_to_doctor(app, a.ph, ids["rx_awaiting"], note="محاولة"),
        lambda: AD.record_administration(app, a.nu, ids["dose"], verified_mrn=ids["mrn"], verified_medication=True,
                                         verified_pharmacist_decision=True, outcome="not_given",
                                         not_given_reason_id=1, reason_text="x"),
        lambda: AD.dose_context(app, a.nu, ids["dose"]),
    ]
    for i, fn in enumerate(attempts):
        with pytest.raises(OutOfScope):
            fn()
    assert _snapshot(tdb) == before, "تغيّر شيء في بيانات المساحة B"
    # القوائم لا تحوي شيئًا من B
    assert not set(ids["patient"]) & {p["id"] for p in P.list_patients(app, a.reg)}
    assert ids["rx_awaiting"] not in {r["id"] for r in RX.list_prescriptions(app, a.ph)}
    assert ids["rx_approved"] not in {d["prescription_id"] for d in AD.dose_worklist(app, a.nu)}
    assert ids["referral"] not in {r["id"] for r in RX.list_referrals(app, a.doc, open_only=False)}
    # إنشاء مريض في A يبقى في A
    p = P.create_patient(app, a.reg, full_name=SYNTHETIC_NAMES[7], age=33, allergy_status="none_known")
    assert p["id"] not in {x["id"] for x in P.list_patients(app, b.reg)}
    # كل محاولة مسجلة في السجل برمز out_of_scope
    rows = tdb.audit_rows()
    assert sum('"code":"out_of_scope"' in r["details"] for r in rows) == len(attempts)
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok


def test_IS2_out_of_scope_reply_equals_genuine_not_found(env):
    tdb = env
    a, b = Space(tdb), Space(tdb)
    pid = P.list_patients(tdb.app, b.reg)[0]["id"]
    rx = RX.list_prescriptions(tdb.app, b.doc)[0]["id"]
    for fn, real, ghost in ((P.get_patient, pid, 10**8), (RX.get_detail, rx, 10**8)):
        sess = a.reg if fn is P.get_patient else a.doc
        with pytest.raises(NotFound) as e1:
            fn(tdb.app, sess, real)
        with pytest.raises(NotFound) as e2:
            fn(tdb.app, sess, ghost)
        assert e1.value.message == e2.value.message  # الرد لا يكشف وجود سجل لزائر آخر


def test_IS3_team_and_visitors_are_isolated_both_ways(env):
    tdb = env
    team_reg = tdb.session("reg.team", "registration")
    team_doc = tdb.session("doc.team", "doctor")
    team_p = P.create_patient(tdb.app, team_reg, full_name="مريض الفريق", age=50, allergy_status="none_known")
    a = Space(tdb)
    a_pid = P.list_patients(tdb.app, a.reg)[0]["id"]
    assert [p["id"] for p in P.list_patients(tdb.app, team_reg)] == [team_p["id"]]
    assert team_p["id"] not in {p["id"] for p in P.list_patients(tdb.app, a.reg)}
    assert RX.list_prescriptions(tdb.app, team_doc) == []
    with pytest.raises(OutOfScope):
        P.get_patient(tdb.app, team_reg, a_pid)
    with pytest.raises(OutOfScope):
        P.get_patient(tdb.app, a.reg, team_p["id"])
    with tdb.admin.engine.connect() as c:
        assert c.execute(text("SELECT space_id FROM patients WHERE id = :i"), {"i": team_p["id"]}).scalar() is None


# ---------------------------------------------------------------- الرمز وانتهاء التجربة
def test_IS4_token_must_match(env):
    tdb = env
    a = Space(tdb, seed=False)
    for bad, code in ((dataclasses.replace(a.reg, space_token="wrong-token"), "trial_space_invalid"),
                      (dataclasses.replace(a.reg, space_token=None), "trial_space_required"),
                      (dataclasses.replace(a.reg, space_id=None), "trial_space_required")):
        with pytest.raises(PermissionDenied) as ei:
            P.list_patients(tdb.app, bad)
        assert ei.value.code == code
    # رمز مساحة أخرى مع رقم هذه المساحة مرفوض
    b = Space(tdb, seed=False)
    with pytest.raises(PermissionDenied) as ei:
        P.list_patients(tdb.app, dataclasses.replace(a.reg, space_token=b.reg.space_token))
    assert ei.value.code == "trial_space_invalid"
    # الرمز لا يُحفظ في القاعدة ولا في السجل، ولا يظهر في تمثيل الجلسة
    with tdb.admin.engine.connect() as c:
        dump = " ".join(str(r) for r in c.execute(text("SELECT * FROM trial_spaces")))
        dump += " ".join(str(r) for r in c.execute(text("SELECT details FROM audit_log")))
    assert a.reg.space_token not in dump and a.reg.space_token not in repr(a.reg)


def test_IS5_end_trial_revokes_immediately_for_all_roles(env):
    tdb = env
    a = Space(tdb)
    other = Space(tdb, seed=False)
    end_trial(tdb.app, a.nu)
    for s in (a.reg, a.doc, a.ph, a.nu):  # كل جلسات المساحة، لا الجلسة التي أنهتها فقط
        with pytest.raises(PermissionDenied) as ei:
            P.list_patients(tdb.app, s)
        assert ei.value.code == "trial_space_ended"
    with pytest.raises(PermissionDenied):
        trial_login(tdb.app, "doctor", TRIAL_PW, space=(a.id, a.reg.space_token))
    with pytest.raises(PermissionDenied):
        switch_trial_role(tdb.app, a.reg, "doctor", TRIAL_PW)
    with pytest.raises(PermissionDenied):
        end_trial(tdb.app, a.reg)  # لا إنهاء مرتين
    assert P.list_patients(tdb.app, other.reg) == []  # مساحة أخرى لا تتأثر
    rows = tdb.audit_rows(action="trial.space_end")
    assert [r["outcome"] for r in rows] == ["success", "denied"]
    # حساب الفريق لا يملك «إنهاء التجربة»
    with pytest.raises(PermissionDenied) as ei:
        end_trial(tdb.app, tdb.session("rn.team", "nurse"))
    assert ei.value.code == "not_trial"


def test_IS6_expired_space_is_refused(env, monkeypatch):
    tdb = env
    monkeypatch.setattr(auth, "SPACE_TTL_HOURS", 0)
    with pytest.raises(PermissionDenied) as ei:
        start_trial(tdb.app, "doctor", TRIAL_PW)  # تنتهي لحظة إنشائها؛ الدخول نفسه يُرفض
    assert ei.value.code == "trial_space_expired"


def test_IS7_space_creation_rate_limit(env, monkeypatch):
    tdb = env
    monkeypatch.setattr(auth, "SPACES_PER_MINUTE", 2)
    start_trial(tdb.app, "doctor", TRIAL_PW)
    start_trial(tdb.app, "doctor", TRIAL_PW)
    from hc.errors import Busy
    with pytest.raises(Busy) as ei:
        start_trial(tdb.app, "doctor", TRIAL_PW)
    assert ei.value.code == "trial_space_rate_limited"


def test_IS8_space_id_is_immutable_in_database(env):
    tdb = env
    a, b = Space(tdb, seed=False), Space(tdb, seed=False)
    p = P.create_patient(tdb.app, a.reg, full_name=SYNTHETIC_NAMES[0], age=40, allergy_status="none_known")
    end_trial(tdb.app, b.reg)  # سطر إلغاء حتى يكون في كل جدول سطر يُحاوَل تعديله أو حذفه
    for val in (b.id, None):
        with pytest.raises(Exception, match="immutable"):
            with tdb.admin.engine.begin() as c:
                c.execute(text("UPDATE patients SET space_id = :s WHERE id = :i"), {"s": val, "i": p["id"]})
    for sql in ("UPDATE trial_spaces SET expires_at = 'x'", "DELETE FROM trial_space_revocations",
                "DELETE FROM trial_spaces"):
        with pytest.raises(Exception):
            with tdb.admin.engine.begin() as c:
                c.execute(text(sql))


def test_IS9_app_role_privileges_on_space_tables(env):
    tdb = env
    if tdb.kind != "postgresql":
        pytest.skip("صلاحيات حساب التطبيق تُختبر على PostgreSQL")
    end_trial(tdb.app, Space(tdb, seed=False).reg)
    for sql in ("UPDATE trial_spaces SET expires_at = 'x'", "DELETE FROM trial_spaces",
                "DELETE FROM trial_space_revocations"):
        with pytest.raises(Exception, match="permission denied"):
            with tdb.app.engine.begin() as c:
                c.execute(text(sql))


# ---------------------------------------------------------------- الدورة الكاملة داخل مساحة واحدة
def test_IS10_full_cycle_switching_roles_in_one_space(env):
    tdb = env
    ref = tdb.ref()
    app = tdb.app
    s = start_trial(app, "registration", TRIAL_PW)
    space = s.space_id
    p = P.create_patient(app, s, full_name=SYNTHETIC_NAMES[9], age=58, allergy_status="has_allergies",
                         allergen_ids=[ref["حساسية-اختبار-أ"]])
    s = switch_trial_role(app, s, "doctor", TRIAL_PW)
    assert s.role == "doctor" and s.space_id == space
    start = _now(tdb).replace(second=0, microsecond=0) + timedelta(minutes=1)
    rx = RX.create_prescription(app, s, patient_id=p["id"], medication_id=ref["دواء-اختبار-أ"], dose="10",
                                frequency_id=ref["test-q8h"], start_at=start, duration_days=1)
    assert any(al["severity"] == "critical" for al in rx["alerts"])
    s = switch_trial_role(app, s, "pharmacist", TRIAL_PW)
    det = RX.get_detail(app, s, rx["prescription_id"])
    crit = [al for al in det["alerts"] if al["severity"] == "critical"][0]
    with pytest.raises(Exception):
        RV.approve(app, s, rx["prescription_id"])  # الاعتماد ممنوع قبل التسوية
    RV.resolve_alert(app, s, crit["id"], evidence=_evidence(crit))
    for al in RX.get_detail(app, s, rx["prescription_id"])["alerts"]:
        if al["state"] == "needs_ack":
            RV.acknowledge_alert(app, s, al["id"])
    assert RV.approve(app, s, rx["prescription_id"]) >= 1
    s = switch_trial_role(app, s, "nurse", TRIAL_PW)
    dose = [d for d in AD.dose_worklist(app, s) if d["prescription_id"] == rx["prescription_id"]][0]
    out = AD.record_administration(app, s, dose["id"], verified_mrn=p["mrn"], verified_medication=True,
                                   verified_pharmacist_decision=True, outcome="given", actual_dose="10",
                                   administered_at=_now(tdb))
    assert out["outcome"] == "given"
    # سلامة السجل، وتسلسل الأدوار في هذه الدورة
    assert verify_chain(tdb.admin.engine, tdb.admin.hmac_key).ok
    trail = [(r["actor_username"], r["action"]) for r in RX.rx_audit_trail(app, s, rx["prescription_id"])]
    assert ("try.dr", "rx.create") in trail and ("try.ph", "alert.resolve") in trail
    assert ("try.ph", "rx.review") in trail and ("try.rn", "dose.document") in trail
    # عُدّل مع فصل حد التبديل: الدخول الأول auth.trial_login، وكل تبديل دور auth.trial_switch
    logins = [r for r in tdb.audit_rows(action="auth.trial_login") if f'"space_id":{space}' in r["details"]]
    switches = [r for r in tdb.audit_rows(action="auth.trial_switch") if f'"space_id":{space}' in r["details"]]
    assert [r["actor_username"] for r in logins] == ["try.reg"]
    assert [r["actor_username"] for r in switches] == ["try.dr", "try.ph", "try.rn"]
    assert len([r for r in tdb.audit_rows(action="auth.logout") if r["actor_username"].startswith("try.")]) == 3


def test_IS11_seeded_scenarios_work_end_to_end(env):
    tdb = env
    a = Space(tdb)
    # عُدّل مع السيناريو 4: المساحة تبدأ بأربعة مرضى بدل ثلاثة
    assert a.seed.problems == [] and len(a.seed.patients) == 4
    pats = {p["full_name"]: p for p in P.list_patients(tdb.app, a.reg)}
    salem, layla, huda = (pats[SYNTHETIC_NAMES[i]] for i in (1, 0, 2))
    assert huda["allergy_status"] == "not_recorded"
    # 1) الممرض يوثّق الجرعة المستحقة لسالم
    dose = [d for d in AD.dose_worklist(tdb.app, a.nu) if d["patient_id"] == salem["id"]][0]
    assert dose["status"] == "due"
    AD.record_administration(tdb.app, a.nu, dose["id"], verified_mrn=salem["mrn"], verified_medication=True,
                             verified_pharmacist_decision=True, outcome="given", actual_dose=dose["planned_dose"],
                             administered_at=_now(tdb))
    # 2) وصفة ليلى تنتظر الصيدلي بتنبيه حرج
    rx = [r for r in RX.list_prescriptions(tdb.app, a.ph) if r["patient_id"] == layla["id"]][0]
    assert rx["status"] == "awaiting_pharmacist" and rx["critical_count"] >= 1
    # 3) الطبيب لا يصف لهدى قبل توثيق حساسيتها
    from hc.errors import ValidationFailed
    ref = tdb.ref()
    start = _now(tdb).replace(second=0, microsecond=0) + timedelta(minutes=1)
    with pytest.raises(ValidationFailed) as ei:
        RX.create_prescription(tdb.app, a.doc, patient_id=huda["id"], medication_id=ref["دواء-اختبار-ب"], dose="10",
                               frequency_id=ref["test-q8h"], start_at=start, duration_days=1)
    assert ei.value.code == "allergy_not_recorded"
    # الزرع مسجل بإجراء مستقل ولا يُحسب في حد دخول الزوار
    assert len(tdb.audit_rows(action="auth.trial_seed_login")) == 2


# ---------------------------------------------------------------- تحديث المخطط من النسخة المنشورة
def test_IS12_upgrade_from_deployed_schema_keeps_data(tdb):
    """ينشئ قاعدة بمخطط النسخة المنشورة حاليًا (git HEAD)، ثم يحدّثها بهذه النسخة."""
    from hc.schema import APP_GRANTS, grant_app_role, init_database, missing_tables, run_sql_script
    old = subprocess.run(["git", "show", f"HEAD:schema/{'sqlite' if tdb.kind == 'sqlite' else 'postgres'}.sql"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    # قاعدة جديدة فارغة لهذه التجربة على المحرك نفسه
    if tdb.kind == "sqlite":
        from conftest import AUDIT_KEY
        from hc.audit import Ctx
        from hc.db import make_engine
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        eng = make_engine(f"sqlite:///{path}")
        run_sql_script(eng, old)
        with eng.begin() as c:
            c.execute(text("INSERT INTO meta(key, value) VALUES ('env', 'test')"))
        admin = app = Ctx(eng, AUDIT_KEY, "test")
        role = None
    else:
        from conftest import create_pg_db, drop_pg_db
        fresh = create_pg_db()
        try:
            with fresh.admin.engine.begin() as c:  # نفرغ المخطط ونعيده بالنسخة القديمة
                c.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT USAGE ON SCHEMA public TO hc_app")
            run_sql_script(fresh.admin.engine, old)
            with fresh.admin.engine.begin() as c:
                c.execute(text("INSERT INTO meta(key, value) VALUES ('env', 'test')"))
            old_tables = {t: g for t, g in APP_GRANTS.items() if t not in
                          ("public_trial_accounts", "trial_spaces", "trial_space_revocations")}
            grant_app_role(fresh.admin.engine, "hc_app", old_tables)
        except Exception:
            drop_pg_db(fresh.db_name)
            raise
        admin, app, role = fresh.admin, fresh.app, "hc_app"
    try:
        assert "public_trial_accounts" in missing_tables(admin.engine)
        admin_users.create_user(admin, operator="pytest", username="reg.old", full_name="x", role="registration",
                                password=tdb.password)
        with admin.engine.begin() as c:  # مريض بصيغة الجدول القديمة (بلا space_id)
            c.execute(text("INSERT INTO patients (mrn, full_name, age, allergy_status, created_by)"
                           " VALUES ('HC-0001', 'مريض قديم', 40, 'none_known', 1)"))
        init_database(admin.engine, "test", app_role=role)
        assert missing_tables(admin.engine) == []
        s = login(app, "reg.old", tdb.password)
        rows = P.list_patients(app, s)  # الفريق يرى بياناته القديمة كما هي
        assert [(r["mrn"], r["full_name"]) for r in rows] == [("HC-0001", "مريض قديم")]
        assert verify_chain(admin.engine, admin.hmac_key).ok
    finally:
        if tdb.kind == "postgresql":
            app.engine.dispose()
            admin.engine.dispose()
            drop_pg_db(fresh.db_name)
