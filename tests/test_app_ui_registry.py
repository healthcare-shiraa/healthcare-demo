"""UI: تدفق سجل المرضى — فتح ملف المريض بعد الحفظ ومن السجل، وصفحة الملف لا تفتح إلا المريض المحدد.

عبر Streamlit AppTest على SQLite، بحساب فريق وبحساب تجريبي (العزل لا يتأثر).
"""
from __future__ import annotations

from streamlit.testing.v1 import AppTest

from conftest import AUDIT_KEY, PASSWORD, ROOT, TRIAL_PW, make_sqlite_db
from hc import admin_users
from hc import patients as P
from hc.auth import login
from hc.trial import SYNTHETIC_NAMES


def _app(db, trial=False):
    import streamlit as st
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    for k, v in {"HC_ENV": "test", "HC_TEST_DATABASE_URL": db.app_url, "HC_TEST_AUDIT_HMAC_KEY": AUDIT_KEY.decode(),
                 "HC_DISPLAY_TZ": "Asia/Aden"}.items():
        at.secrets[k] = v
    if trial:
        for r, pw in TRIAL_PW.items():
            at.secrets[f"HC_TEST_TRIAL_PW_{r.upper()}"] = pw
    return at


def _team(db):
    db.user("reg1", "registration")
    at = _app(db)
    at.run()
    [t for t in at.text_input if t.label == "اسم المستخدم"][0].input("reg1")
    [t for t in at.text_input if t.label == "كلمة السر"][0].input(PASSWORD)
    [b for b in at.button if b.label == "دخول"][0].click().run()
    return at


def _nav(at):
    return [r for r in at.radio if r.label == "القسم"][0]


def _opened_mrn(at):
    """رقم المريض الظاهر في شريط المريض (hc-banner)، أو None إن لم يُفتح ملف."""
    import re
    for m in at.markdown:
        if 'class="hc-banner"' in m.value:
            return re.search(r"HC-\d{4}", m.value).group(0)
    return None


def test_UR1_open_file_right_after_saving(tmp_path):
    db = make_sqlite_db(tmp_path)
    at = _team(db)
    P.create_patient(db.app, login(db.app, "reg1", PASSWORD), full_name="مريض سابق", age=50,
                     allergy_status="none_known")  # HC-0001 أول القائمة
    _nav(at).set_value("إضافة مريض").run()
    [t for t in at.text_input if t.label.startswith("الاسم الافتراضي")][0].input("مريض جديد")
    [t for t in at.text_input if t.label.startswith("العمر (18")][0].input("44")
    [r for r in at.radio if r.label == "حالة الحساسية"][0].set_value("none_known")
    [b for b in at.button if b.label == "حفظ المريض"][0].click().run()
    assert any("HC-0002" in x.value for x in at.success)
    btn = [b for b in at.button if b.label == "فتح ملف المريض HC-0002"]
    assert btn, [b.label for b in at.button]
    btn[0].click().run()
    assert not at.exception, at.exception
    assert _nav(at).value == "ملف المريض"
    assert _opened_mrn(at) == "HC-0002"          # المريض الجديد، لا أول القائمة


def test_UR2_open_any_patient_from_registry(tmp_path):
    db = make_sqlite_db(tmp_path)
    at = _team(db)
    s = login(db.app, "reg1", PASSWORD)
    ids = [P.create_patient(db.app, s, full_name=f"مريض {i}", age=40 + i, allergy_status="none_known")["id"]
           for i in range(3)]
    _nav(at).set_value("المرضى").run()
    assert {b.key for b in at.button if b.label == "فتح الملف"} == {f"open_{i}" for i in ids}
    [b for b in at.button if b.key == f"open_{ids[1]}"][0].click().run()
    assert _nav(at).value == "ملف المريض" and _opened_mrn(at) == "HC-0002"
    _nav(at).set_value("المرضى").run()
    [b for b in at.button if b.key == f"open_{ids[2]}"][0].click().run()
    assert _opened_mrn(at) == "HC-0003"


def test_UR3_file_page_does_not_open_first_patient_by_itself(tmp_path):
    db = make_sqlite_db(tmp_path)
    at = _team(db)
    s = login(db.app, "reg1", PASSWORD)
    for i in range(2):
        P.create_patient(db.app, s, full_name=f"مريض {i}", age=40, allergy_status="none_known")
    _nav(at).set_value("ملف المريض").run()
    assert not at.exception, at.exception
    assert _opened_mrn(at) is None
    assert any("اختر مريضًا" in m.value for m in at.markdown)
    sel = [x for x in at.selectbox if x.label == "اختر المريض"][0]
    assert sel.value is None
    with db.admin.engine.connect() as c:
        from sqlalchemy import text
        second = c.execute(text("SELECT id FROM patients WHERE mrn = 'HC-0002'")).scalar_one()
    sel.set_value(second).run()  # اختيار يدوي للمريض الثاني
    assert _opened_mrn(at) == "HC-0002"


def test_UR4_trial_registry_shows_only_own_space_and_opens_file(tmp_path):
    db = make_sqlite_db(tmp_path)
    db.setup_cycle()
    for r, pw in TRIAL_PW.items():
        admin_users.create_trial_user(db.admin, operator="pytest", role=r, password=pw)
    team = db.session("reg.team", "registration")
    P.create_patient(db.app, team, full_name="مريض الفريق", age=50, allergy_status="none_known")
    at = _app(db, trial=True)
    at.run()
    [b for b in at.button if b.label == "جرّب كموظف تسجيل"][0].click().run()
    own = {p["id"] for p in P.list_patients(db.app, at.session_state["session"])}
    keys = {b.key for b in at.button if b.label == "فتح الملف"}
    assert keys == {f"open_{i}" for i in own} and len(own) == 4   # لا يظهر مريض الفريق
    pid = sorted(own)[-1]
    [b for b in at.button if b.key == f"open_{pid}"][0].click().run()
    assert _nav(at).value == "ملف المريض"
    assert SYNTHETIC_NAMES[3] in " ".join(m.value for m in at.markdown if 'class="hc-banner"' in m.value)
