"""الميزات المضافة من مقارنة health-care.zip: لوحة المؤشرات والتقارير، وسجل التنبيهات والقرارات،
وعرض سجل التدقيق والتحقق من سلامته، والقواعد الفعّالة وحسابي. على SQLite وPostgreSQL.

يثبت:
- صلاحيات الأدوار الأربعة: موظف التسجيل يرى ما يخص المرضى فقط، وسجل التنبيهات للأدوار السريرية فقط،
  والرفض يُسجَّل في السجل.
- عزل المساحات: الأرقام والأسطر محصورة في مساحة المستخدم، ولا يرى الفريق بيانات الزوار.
- الأرقام تتبع دورة الوصفة الفعلية، ومنها محاولة توثيق «أُعطيت» التي منعها النظام.
- القراءة لا تكتب شيئًا: لا أسطر سجل جديدة عند النجاح، ولا تغيير في البيانات، والقواعد كما حمّلها المالك.
- سلامة سلسلة السجل تُفحص دون تعديل، وعدد أسطر السجل الكلي لا يُعرض للزائر.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from conftest import TRIAL_PW
from hc import insights as IN
from hc import prescriptions as RX
from hc.auth import start_trial
from hc.errors import PermissionDenied
from test_block_scenario import ILL, Visitor, demo  # noqa: F401  (demo: fixture القواعد التوضيحية الفعلية)

CLINICAL_ENTITIES = {"patient", "prescription", "alert", "dose", "referral"}


def _audit_count(db) -> int:
    return db.count("audit_log")


def _space_patient_ids(db, space_id) -> set[str]:
    with db.admin.engine.connect() as c:
        return {str(r[0]) for r in c.execute(text("SELECT id FROM patients WHERE space_id = :s"), {"s": space_id})}


def test_I1_dashboard_counts_match_space_and_role(demo):
    v = Visitor(demo)
    d = IN.dashboard(demo.app, v.ph)
    assert d["patients"]["total"] == 4
    with demo.admin.engine.connect() as c:
        rx_total = c.execute(text("SELECT count(*) FROM prescriptions rx JOIN patients p ON p.id = rx.patient_id"
                                  " WHERE p.space_id = :s"), {"s": v.reg.space_id}
                             ).scalar_one()
        alerts_total = c.execute(text("SELECT count(*) FROM alerts a JOIN prescriptions rx ON rx.id = a.prescription_id"
                                      " JOIN patients p ON p.id = rx.patient_id WHERE p.space_id = :s"),
                                 {"s": v.reg.space_id}).scalar_one()
    assert d["prescriptions"]["total"] == rx_total > 0
    assert d["alerts"]["total"] == alerts_total > 0
    assert sum(d["alerts"]["by_state"].values()) == alerts_total
    assert d["prescriptions"]["by_status"].get("awaiting_pharmacist", 0) >= 1
    # موظف التسجيل: قسم المرضى فقط
    r = IN.dashboard(demo.app, v.reg)
    assert r["patients"]["total"] == 4 and set(r) == {"role", "patients"}
    # الأدوار السريرية الثلاثة تحصل على الأرقام نفسها في المساحة نفسها
    for s in (v.doc, v.nu):
        assert IN.dashboard(demo.app, s)["alerts"]["total"] == alerts_total


def test_I2_role_permissions_and_denials_are_audited(demo):
    v = Visitor(demo)
    with pytest.raises(PermissionDenied):
        IN.alerts_log(demo.app, v.reg)
    row = demo.audit_rows(action="insights.alerts")[-1]
    assert (row["outcome"], row["actor_role"]) == ("denied", "registration")
    for s in (v.doc, v.ph, v.nu):
        assert IN.alerts_log(demo.app, s)
    # موظف التسجيل يرى في سجل التدقيق كيانات المرضى فقط
    reg_rows = IN.audit_entries(demo.app, v.reg, limit=500)
    assert reg_rows and {r["entity_type"] for r in reg_rows} == {"patient"}
    ph_rows = IN.audit_entries(demo.app, v.ph, limit=500)
    assert {r["entity_type"] for r in ph_rows} <= CLINICAL_ENTITIES
    assert {"patient", "prescription"} <= {r["entity_type"] for r in ph_rows}
    # بلا جلسة: رفض
    with pytest.raises(PermissionDenied):
        IN.dashboard(demo.app, None)


def test_I3_isolation_between_spaces_and_team(demo):
    a, b = Visitor(demo), Visitor(demo)
    pa, pb = _space_patient_ids(demo, a.reg.space_id), _space_patient_ids(demo, b.reg.space_id)
    assert pa and pb and not pa & pb
    for rows, own, other in ((IN.audit_entries(demo.app, a.ph, limit=500), pa, pb),
                             (IN.audit_entries(demo.app, b.ph, limit=500), pb, pa)):
        patient_ids = {r["entity_id"] for r in rows if r["entity_type"] == "patient"}
        assert patient_ids and patient_ids <= own and not patient_ids & other
    a_alerts = {x["id"] for x in IN.alerts_log(demo.app, a.ph)}
    b_alerts = {x["id"] for x in IN.alerts_log(demo.app, b.ph)}
    assert a_alerts and b_alerts and not a_alerts & b_alerts
    # الإجراءات في مساحة لا تغيّر أرقام الأخرى
    before_b = IN.dashboard(demo.app, b.ph)
    with pytest.raises(Exception):
        a.give()                                   # محاولة ممنوعة في المساحة A
    assert IN.dashboard(demo.app, b.ph) == before_b
    assert IN.dashboard(demo.app, a.ph)["blocked_documentation"] == 1
    # حساب الفريق لا يرى بيانات الزوار
    team = demo.session("ph.team", "pharmacist")
    t = IN.dashboard(demo.app, team)
    assert t["patients"]["total"] == 0 and t["alerts"]["total"] == 0 and t["blocked_documentation"] == 0
    assert IN.audit_entries(demo.app, team) == [] and IN.alerts_log(demo.app, team) == []


def test_I4_blocked_documentation_counted_and_cycle_reflected(demo):
    v = Visitor(demo)
    base = IN.dashboard(demo.app, v.ph)
    assert base["blocked_documentation"] == 0
    with pytest.raises(Exception) as ei:
        v.give()
    assert getattr(ei.value, "code", "") == "blocked_critical_alert"   # منع توثيق الإعطاء
    after = IN.dashboard(demo.app, v.ph)
    assert after["blocked_documentation"] == 1
    assert after["administrations"] == base["administrations"]         # لم يُحفظ أي توثيق
    denied = IN.audit_entries(demo.app, v.ph, action="dose.document", outcome="denied")
    assert len(denied) == 1 and denied[0]["entity_id"] == str(v.dose["id"])
    assert denied[0]["details"]["code"] == "blocked_critical_alert"


def test_I5_reads_write_nothing_and_rules_match_loaded_file(demo):
    v = Visitor(demo)
    before = (_audit_count(demo), demo.count("prescriptions"), demo.count("alerts"), demo.count("rule_versions"))
    for s in (v.reg, v.doc, v.ph, v.nu):
        IN.dashboard(demo.app, s)
        IN.audit_entries(demo.app, s)
        IN.active_rules(demo.app, s)
        IN.audit_integrity(demo.app, s)
    for s in (v.doc, v.ph, v.nu):
        IN.alerts_log(demo.app, s)
    after = (_audit_count(demo), demo.count("prescriptions"), demo.count("alerts"), demo.count("rule_versions"))
    assert after == before
    rules = IN.active_rules(demo.app, v.nu)
    assert rules["kind"] == "illustrative"
    assert sorted(r["code"] for r in rules["rules"]) == sorted(r["code"] for r in ILL["rules"])
    by_code = {r["code"]: r for r in ILL["rules"]}
    for r in rules["rules"]:
        src = by_code[r["code"]]
        assert (r["severity"], r["rule_type"], r["resolution_policy"], r["existing_rx_policy"]) == \
               (src["severity"], src["type"], src["resolution_policy"], src["existing_prescription_policy"])
        assert r["lookback_hours"] == src.get("lookback_hours")
        assert len(r["conditions"]) == len(src["conditions"])
    assert rules["policies"]


def test_I6_audit_integrity_readonly_and_hides_total_from_visitors(demo):
    v = Visitor(demo)
    rep = IN.audit_integrity(demo.app, v.nu)
    assert rep["ok"] is True and "count" not in rep and "problems" not in rep
    team = demo.session("rn.team", "nurse")
    rep_t = IN.audit_integrity(demo.app, team)
    assert rep_t["ok"] is True and rep_t["count"] == _audit_count(demo)


def test_I7_audit_filters_and_limit(demo):
    v = Visitor(demo)
    rows = IN.audit_entries(demo.app, v.ph, limit=3)
    assert len(rows) == 3 and [r["seq"] for r in rows] == sorted((r["seq"] for r in rows), reverse=True)
    assert all(len(r["entry_hash_short"]) == 12 for r in rows)
    ok_rows = IN.audit_entries(demo.app, v.ph, outcome="success", limit=500)
    assert ok_rows and {r["outcome"] for r in ok_rows} == {"success"}
    rx_rows = IN.audit_entries(demo.app, v.ph, action="rx.create", limit=500)
    assert rx_rows and {r["action"] for r in rx_rows} == {"rx.create"}
    assert len(IN.audit_entries(demo.app, v.ph, limit=10_000)) <= IN.AUDIT_LIMIT_MAX


def test_I8_alerts_log_states_match_existing_logic(demo):
    v = Visitor(demo)
    rows = IN.alerts_log(demo.app, v.ph)
    for r in rows:
        detail = RX.get_detail(demo.app, v.ph, r["prescription_id"])
        match = [a for a in detail["alerts"] if a["id"] == r["id"]]
        assert match and RX.alert_state(match[0]) == r["state"]


def test_I9_trial_space_without_activity_is_empty(demo):
    s = start_trial(demo.app, "nurse", TRIAL_PW)     # مساحة بلا زرع
    d = IN.dashboard(demo.app, s)
    assert d["patients"]["total"] == 0 and d["prescriptions"]["total"] == 0 and d["alerts"]["total"] == 0
    assert IN.audit_entries(demo.app, s) == []


def test_I10_probe_from_another_space_not_shown_to_owner(demo):
    """محاولة زائر B قراءة مريض أو توثيق جرعة في مساحة A تُسجَّل على معرّف كيان A (رفض out_of_scope)،
    لكنها نشاط B: لا تظهر في سجل A ولا تُحسب في محاولات التوثيق الممنوعة لـ A. والرفض نفسه يبقى في السجل."""
    from hc import patients as P
    a, b = Visitor(demo), Visitor(demo)
    before_rows = {r["seq"] for r in IN.audit_entries(demo.app, a.ph, limit=500)}
    with pytest.raises(Exception):
        P.get_patient(demo.app, b.reg, a.fahd["id"])          # قراءة من مساحة أخرى
    with pytest.raises(Exception):
        b.give(a.dose)                                          # توثيق جرعة مساحة أخرى
    oos = [r for r in demo.audit_rows() if '"code":"out_of_scope"' in r["details"]]
    assert len(oos) == 2                                        # الرفض مسجّل في السجل فعلًا
    after_rows = {r["seq"] for r in IN.audit_entries(demo.app, a.ph, limit=500)}
    assert after_rows == before_rows
    assert not {r["seq"] for r in oos} & {r["seq"] for r in IN.audit_entries(demo.app, a.reg, limit=500)}
    assert IN.dashboard(demo.app, a.ph)["blocked_documentation"] == 0
    assert IN.dashboard(demo.app, b.ph)["blocked_documentation"] == 0
