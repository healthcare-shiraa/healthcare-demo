"""السيناريو 4 (منع الإعطاء عند الممرض) بالقواعد التوضيحية الفعلية لنسخة العرض (demo/)، على SQLite وPostgreSQL.

يثبت:
- أن السيناريو يُبنى من قاعدة موجودة فعلًا في الملف (لا قواعد جديدة)، وأن عدد القواعد لا يتغير.
- أن الخادم يرفض «أُعطيت» ولا يحفظ أي سطر إعطاء، ويسجل الرفض باسم الممرض ودوره.
- أن «لم تُعطَ» تبقى مقبولة، وأن المنع يُرفع فقط بقرار الصيدلي على الوصفة الأحدث (كما في الدليل).
- أن السيناريوهات الثلاثة الأخرى لم تتأثر، وأن محاولة المنع في مساحة لا تمس مساحة أخرى.
- عبر الواجهة: زر التوثيق ليس معطّلًا، والمحاولة تصل إلى الخادم فيرفضها ويُعرض السبب.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import text

from conftest import DEMO_AUDIT_KEY, PG_SUPER, ROOT, TRIAL_PW, create_pg_db, drop_pg_db, make_sqlite_db
from hc import admin_users
from hc import administration as AD
from hc import patients as P
from hc import prescriptions as RX
from hc import review as RV
from hc.audit import verify_chain
from hc.auth import start_trial, trial_login
from hc.db import db_now
from hc.reference import set_policy
from hc.rules import load_ruleset
from hc.scenarios import seed_space
from hc.timefmt import parse_utc
from hc.trial import SYNTHETIC_NAMES

ILL = json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8"))
ILL_POL = {k: v for k, v in json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8")).items()
           if not k.startswith("_")}
BLOCK_RULES = {r["code"] for r in ILL["rules"] if r["type"] == "interaction" and r["severity"] == "critical"
               and r.get("existing_prescription_policy") == "block_until_resolved"}


def _prepare(db):
    for c in (db.admin, db.app):
        c.env, c.allow_illustrative = "demo", True
    load_ruleset(db.admin, ILL, operator="pytest")
    for k, v in ILL_POL.items():
        set_policy(db.admin, operator="pytest", key=k, value=v, synthetic=True)
    for r, pw in TRIAL_PW.items():
        admin_users.create_trial_user(db.admin, operator="pytest", role=r, password=pw)
    return db


@pytest.fixture(params=["sqlite", "postgresql"])
def demo(request, tmp_path, pg_roles):
    if request.param == "sqlite":
        db = _prepare(make_sqlite_db(tmp_path, name="demo.db", env="demo"))
        yield db
        db.app.engine.dispose()
        return
    if not PG_SUPER:
        pytest.skip("PostgreSQL غير متاح")
    db = _prepare(create_pg_db(env="demo"))
    yield db
    db.app.engine.dispose()
    db.admin.engine.dispose()
    drop_pg_db(db.db_name)


class Visitor:
    def __init__(self, db):
        self.db = db
        self.reg = start_trial(db.app, "registration", TRIAL_PW)
        self.seed = seed_space(db.app, self.reg, TRIAL_PW)
        sp = (self.reg.space_id, self.reg.space_token)
        self.doc, self.ph, self.nu = (trial_login(db.app, r, TRIAL_PW, space=sp)
                                      for r in ("doctor", "pharmacist", "nurse"))
        pats = {p["full_name"]: p for p in P.list_patients(db.app, self.reg)}
        self.fahd = pats[SYNTHETIC_NAMES[3]]
        rxs = [r for r in RX.list_prescriptions(db.app, self.ph) if r["patient_id"] == self.fahd["id"]]
        self.rx_old = [r for r in rxs if r["status"] == "approved"][0]
        self.rx_new = [r for r in rxs if r["status"] == "awaiting_pharmacist"][0]
        self.dose = [d for d in AD.dose_worklist(db.app, self.nu)
                     if d["prescription_id"] == self.rx_old["id"]][0]

    def give(self, dose=None):
        dose = dose or self.dose
        with self.db.app.engine.connect() as c:
            now = parse_utc(db_now(c))
        return AD.record_administration(self.db.app, self.nu, dose["id"], verified_mrn=self.fahd["mrn"],
                                        verified_medication=True, verified_pharmacist_decision=True,
                                        outcome="given", actual_dose=dose["planned_dose"], administered_at=now)


def _adm_count(db, dose_id):
    with db.admin.engine.connect() as c:
        return c.execute(text("SELECT count(*) FROM administrations WHERE scheduled_dose_id = :d"),
                         {"d": dose_id}).scalar_one()


def test_B1_scenario_uses_existing_illustrative_rule_only(demo):
    with demo.admin.engine.connect() as c:
        rules_before = c.execute(text("SELECT count(*) FROM rule_versions")).scalar_one()
    v = Visitor(demo)
    assert v.seed.problems == [] and len(v.seed.patients) == 4
    alerts = RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"]
    crit = [a for a in alerts if a["severity"] == "critical"]
    assert len(crit) == 1 and crit[0]["code"] in BLOCK_RULES          # قاعدة موجودة في demo/ فعلًا
    assert crit[0]["ruleset_kind"] == "illustrative"
    assert crit[0]["related_prescription_id"] == v.rx_old["id"]       # التنبيه يشير إلى الوصفة المعتمدة
    with demo.admin.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM rule_versions")).scalar_one() == rules_before == len(ILL["rules"])
    assert v.dose["status"] == "due"
    assert AD.dose_context(demo.app, v.nu, v.dose["id"])["blocks"]   # المنع ظاهر قبل المحاولة
    steps = " ".join(v.seed.block_steps)
    assert crit[0]["code"] in steps and v.fahd["mrn"] in steps and "أُعطيت" in steps
    # الدليل يذكر مدة الاستحقاق من إعداد العرض الفعلي (60)، وأن الاعتماد إعداد سيناريو لا اعتماد سريري
    assert ILL_POL["dose_window_minutes"] == "60" and "نحو 60 دقيقة" in steps
    assert "ليس مراجعة أو اعتمادًا سريريًا حقيقيًا" in steps
    review = RX.get_detail(demo.app, v.nu, v.rx_old["id"])["review"]
    assert "ليس اعتمادًا سريريًا" in review["note"]


def test_B2_server_refuses_given_and_saves_nothing(demo):
    v = Visitor(demo)
    adm_before = demo.count("administrations")
    with pytest.raises(AD.Blocked) as ei:
        v.give()
    assert ei.value.code == "blocked_critical_alert"
    assert any(code in ei.value.message for code in BLOCK_RULES)     # سبب الرفض يذكر القاعدة
    assert _adm_count(demo, v.dose["id"]) == 0 and demo.count("administrations") == adm_before
    row = demo.audit_rows(action="dose.document")[-1]
    assert (row["outcome"], row["actor_username"], row["actor_role"]) == ("denied", "try.rn", "nurse")
    assert '"code":"blocked_critical_alert"' in row["details"]
    assert verify_chain(demo.admin.engine, demo.admin.hmac_key).ok


def test_B3_not_given_still_allowed_and_block_lifts_only_after_pharmacist(demo):
    v = Visitor(demo)
    with pytest.raises(AD.Blocked):
        v.give()
    # الصيدلي يقرر على الوصفة الأحدث كما يقول الدليل (القاعدة return_only ← إعادة؛ وإلا تسوية)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    if crit["resolution_policy"] == "return_only":
        RV.return_to_doctor(demo.app, v.ph, v.rx_new["id"], note="تداخل حرج مع وصفة قائمة (سيناريو تجريبي)")
    else:
        RV.resolve_alert(demo.app, v.ph, crit["id"],
                         evidence={q["id"]: (True if q["evidence"] == "confirm" else "تحقق") for q in crit["requirements"]})
    assert AD.dose_context(demo.app, v.nu, v.dose["id"])["blocks"] == []
    assert v.give()["outcome"] == "given" and _adm_count(demo, v.dose["id"]) == 1


def test_B3b_not_given_is_accepted_while_blocked(demo):
    v = Visitor(demo)
    with demo.admin.engine.connect() as c:
        reason = c.execute(text("SELECT id FROM not_given_reasons WHERE requires_text = :f ORDER BY id"),
                           {"f": False}).scalar()
    out = AD.record_administration(demo.app, v.nu, v.dose["id"], verified_mrn=v.fahd["mrn"], verified_medication=True,
                                   verified_pharmacist_decision=True, outcome="not_given", not_given_reason_id=reason)
    assert out["outcome"] == "not_given"


def test_B4_other_scenarios_unaffected_and_spaces_isolated(demo):
    a, b = Visitor(demo), Visitor(demo)
    pats = {p["full_name"]: p for p in P.list_patients(demo.app, a.reg)}
    salem, layla, huda = (pats[SYNTHETIC_NAMES[i]] for i in (1, 0, 2))
    assert huda["allergy_status"] == "not_recorded" and layla["allergy_status"] == "has_allergies"
    # سالم: جرعته مستحقة وبلا أي منع، وتُوثَّق «أُعطيت» عاديًا
    sd = [d for d in AD.dose_worklist(demo.app, a.nu) if d["patient_id"] == salem["id"]][0]
    assert AD.dose_context(demo.app, a.nu, sd["id"]) ["blocks"] == []
    with demo.app.engine.connect() as c:
        now = parse_utc(db_now(c))
    AD.record_administration(demo.app, a.nu, sd["id"], verified_mrn=salem["mrn"], verified_medication=True,
                             verified_pharmacist_decision=True, outcome="given", actual_dose=sd["planned_dose"],
                             administered_at=now)
    # ليلى: وصفتها تنتظر الصيدلي بتنبيه الحساسية وحده
    lrx = [r for r in RX.list_prescriptions(demo.app, a.ph) if r["patient_id"] == layla["id"]][0]
    codes = [x["code"] for x in RX.get_detail(demo.app, a.ph, lrx["id"])["alerts"]]
    assert lrx["status"] == "awaiting_pharmacist" and codes == ["D-R1"]
    # محاولة المنع ثم رفعه في A لا تمس سيناريو المنع في B
    with pytest.raises(AD.Blocked):
        a.give()
    RV.return_to_doctor(demo.app, a.ph, a.rx_new["id"], note="سيناريو")
    assert AD.dose_context(demo.app, b.nu, b.dose["id"])["blocks"]
    assert RX.get_detail(demo.app, b.ph, b.rx_new["id"])["status"] == "awaiting_pharmacist"
    assert _adm_count(demo, b.dose["id"]) == 0
    with pytest.raises(AD.Blocked):
        b.give()


def test_B5_ui_lets_nurse_submit_and_shows_server_refusal(pg_roles):
    """عبر الواجهة (AppTest): الزر غير معطّل، والطلب يصل للخادم فيرفضه ويُعرض السبب. demo يتطلب PostgreSQL."""
    if not PG_SUPER:
        pytest.skip("PostgreSQL غير متاح")
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    db = _prepare(create_pg_db(env="demo"))
    try:
        st.cache_resource.clear()
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
        for k, val in {"HC_ENV": "demo", "HC_DEMO_DATABASE_URL": db.app_url, "HC_DISPLAY_TZ": "Asia/Aden",
                       "HC_DEMO_AUDIT_HMAC_KEY": DEMO_AUDIT_KEY.decode(),
                       "HC_DEMO_ALLOW_ILLUSTRATIVE_RULES": "true",
                       **{f"HC_DEMO_TRIAL_PW_{r.upper()}": pw for r, pw in TRIAL_PW.items()}}.items():
            at.secrets[k] = val
        at.run()
        [b for b in at.button if b.label == "جرّب كممرض"][0].click().run()
        assert not at.exception, at.exception
        guide = "\n".join(m.value for m in at.markdown)
        assert "سيناريو المنع" in guide and "يرفض الخادم العملية" in guide
        sel = [s for s in at.selectbox if s.label == "اختر الجرعة للتحقق والتوثيق"][0]
        with db.admin.engine.connect() as c:  # أول جرعة من الوصفة المعتمدة لفهد (المريض 4)
            mrn, planned_dose, dose_id = c.execute(text(
                "SELECT p.mrn, d.planned_dose, d.id FROM scheduled_doses d JOIN prescriptions rx"
                " ON rx.id = d.prescription_id JOIN patients p ON p.id = rx.patient_id"
                " WHERE p.full_name = :n AND rx.status = 'approved' ORDER BY d.dose_number LIMIT 1"),
                {"n": SYNTHETIC_NAMES[3]}).one()
        assert any(mrn in o for o in sel.options)
        sel.set_value(dose_id).run()
        assert any("يُمنع توثيق الإعطاء الآن" in m.value for m in at.markdown)
        [t for t in at.text_input if t.label == "رقم المريض كما على سوار التعريف"][0].input(mrn)
        for cb in at.checkbox:
            if cb.label.startswith("تحققتُ"):
                cb.check()
        [t for t in at.text_input if t.label.startswith("الجرعة الفعلية")][0].input(planned_dose)
        btn = [b for b in at.button if b.label == "توثيق"][0]
        assert not btn.disabled                                  # ليس معطّلًا في الواجهة
        btn.click().run()
        assert not at.exception, at.exception
        errs = " ".join(e.value for e in at.error)
        assert "غير مسموح" in errs and "يُمنع توثيق الإعطاء" in errs
        assert _adm_count(db, dose_id) == 0
        assert db.audit_rows(action="dose.document")[-1]["outcome"] == "denied"
    finally:
        db.app.engine.dispose()
        db.admin.engine.dispose()
        drop_pg_db(db.db_name)
