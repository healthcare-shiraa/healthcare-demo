"""UI: صفحة الدخول بأزرار التجربة (المرحلة 1)، والشريط العلوي وتبديل الدور وإنهاء التجربة والعزل (المرحلة 2).
عبر Streamlit AppTest على SQLite.

تعديلات المرحلة 2 على اختبارات المرحلة 1 (سلوك مقصود): UT2 صار يُنهي التجربة بزر «إنهاء التجربة»
بدل «تسجيل الخروج»، وUT3 صار يتوقع رقم المريض بعد المرضى المزروعين في المساحة (4 منذ إضافة سيناريو المنع؛ كانوا 3)، وكذلك UT11.
تعديل مع إصلاح الزرع: _db يحمّل قواعد الدورة الوهمية (setup_cycle)، لأن التجربة لم تعد تُفتح بمساحة ناقصة.
"""
from __future__ import annotations

from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from conftest import AUDIT_KEY, ROOT, TRIAL_PW, make_sqlite_db
from hc import admin_users
from hc.trial import SYNTHETIC_NAMES

LABELS = ["جرّب كموظف تسجيل", "جرّب كطبيب", "جرّب كصيدلي", "جرّب كممرض"]


def _app(db, trial=True):
    import streamlit as st
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    at.secrets["HC_ENV"] = "test"
    at.secrets["HC_TEST_DATABASE_URL"] = db.app_url
    at.secrets["HC_TEST_AUDIT_HMAC_KEY"] = AUDIT_KEY.decode()
    at.secrets["HC_DISPLAY_TZ"] = "Asia/Aden"
    if trial:
        for role, pw in TRIAL_PW.items():
            at.secrets[f"HC_TEST_TRIAL_PW_{role.upper()}"] = pw
    return at


def _db(tmp_path):
    db = make_sqlite_db(tmp_path)
    # أُضيف مع جعل الزرع «كاملًا أو لا مساحة»: بلا قواعد محمّلة لا تُفتح تجربة (كانت تُفتح ناقصة مع تحذير)
    db.setup_cycle()
    for role, pw in TRIAL_PW.items():
        admin_users.create_trial_user(db.admin, operator="pytest", role=role, password=pw)
    return db


def _all_text(at) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [b.label for b in at.button] + [t.label for t in at.text_input]
    return "\n".join(str(p) for p in parts)


def _btn(at, label):
    return [b for b in at.button if b.label == label][0]


def test_UT1_login_page_shows_four_trial_buttons_and_no_passwords(tmp_path):
    at = _app(_db(tmp_path))
    at.run()
    assert not at.exception, at.exception
    assert [b.label for b in at.button if b.label.startswith("جرّب")] == LABELS
    page = _all_text(at)
    for pw in TRIAL_PW.values():
        assert pw not in page
    assert "اصطناعية" in page and "غير معتمدة سريريًا" in page
    # نموذج الفريق ما زال موجودًا (داخل قسم قابل للطي)
    assert [t for t in at.text_input if t.label == "اسم المستخدم"]


def test_UT2_trial_button_logs_in_with_role_and_badge(tmp_path):
    db = _db(tmp_path)
    at = _app(db)
    at.run()
    _btn(at, "جرّب كطبيب").click().run()
    assert not at.exception, at.exception
    assert [r for r in at.radio if r.label == "القسم"]
    side = "\n".join(m.value for m in at.sidebar.markdown)
    assert "حساب تجريبي عام" in side and "الطبيب" in side
    with db.admin.engine.connect() as c:
        row = c.execute(text("SELECT outcome, actor_username FROM audit_log WHERE action='auth.trial_login'"
                             " ORDER BY seq DESC LIMIT 1")).one()
    assert tuple(row) == ("success", "try.dr")
    # إنهاء التجربة يعيد إلى صفحة الدخول
    [b for b in at.sidebar.button if b.label == "إنهاء التجربة"][0].click().run()
    assert [b.label for b in at.button if b.label.startswith("جرّب")] == LABELS


def test_UT3_trial_registration_picks_synthetic_name(tmp_path):
    db = _db(tmp_path)
    db.setup_cycle()
    at = _app(db)
    at.run()
    _btn(at, "جرّب كموظف تسجيل").click().run()
    [r for r in at.radio if r.label == "القسم"][0].set_value("إضافة مريض").run()
    assert not [t for t in at.text_input if t.label.startswith("الاسم الافتراضي")]  # لا نص حر
    sel = [s for s in at.selectbox if s.label.startswith("الاسم الاصطناعي")][0]
    sel.set_value(SYNTHETIC_NAMES[4])
    [t for t in at.text_input if t.label.startswith("العمر (18")][0].input("52")
    [r for r in at.radio if r.label == "حالة الحساسية"][0].set_value("none_known")
    _btn(at, "حفظ المريض").click().run()
    assert not at.exception, at.exception
    assert any("HC-0005" in s.value for s in at.success)  # بعد المرضى الأربعة المزروعين في المساحة
    with db.admin.engine.connect() as c:
        assert c.execute(text("SELECT full_name FROM patients WHERE mrn = 'HC-0005'")).scalar_one() == SYNTHETIC_NAMES[4]


def test_UT4_typing_trial_account_in_form_is_refused(tmp_path):
    at = _app(_db(tmp_path))
    at.run()
    [t for t in at.text_input if t.label == "اسم المستخدم"][0].input("try.dr")
    [t for t in at.text_input if t.label == "كلمة السر"][0].input(TRIAL_PW["doctor"])
    _btn(at, "دخول").click().run()
    assert any("جرّب كـ" in e.value for e in at.error)
    assert not [r for r in at.radio if r.label == "القسم"]


def test_UT5_without_trial_config_no_trial_buttons(tmp_path):
    at = _app(_db(tmp_path), trial=False)
    at.run()
    assert not [b for b in at.button if b.label.startswith("جرّب")]
    assert [t for t in at.text_input if t.label == "اسم المستخدم"]


def test_UT6_old_schema_shows_clear_message(tmp_path):
    db = make_sqlite_db(tmp_path)
    with db.admin.engine.begin() as c:
        c.execute(text("DROP TABLE public_trial_accounts"))
    at = _app(db, trial=False)
    at.run()
    assert any("تحديث المخطط" in e.value for e in at.error)


# ---------------------------------------------------------------- المرحلة 2: الشريط العلوي والتبديل والإنهاء والعزل
def _start(db, label="جرّب كموظف تسجيل"):
    at = _app(db)
    at.run()
    _btn(at, label).click().run()
    assert not at.exception, at.exception
    return at


def _labels(at):
    return [b.label for b in at.button]


def test_UT7_top_bar_actions_for_trial_and_team(tmp_path):
    db = _db(tmp_path)
    db.setup_cycle()
    at = _start(db)
    assert "إنهاء التجربة" in _labels(at) and "تبديل الحساب" not in _labels(at)
    top = "\n".join(m.value for m in at.markdown)
    assert "زائر تجريبي" in top and "مساحة خاصة بك" in top and "تحديث الصفحة" in top
    assert any("دليل التجربة" in x.label for x in at.expander)
    db.user("rn.team", "nurse")
    t = _app(db, trial=True)
    t.run()
    [x for x in t.text_input if x.label == "اسم المستخدم"][0].input("rn.team")
    [x for x in t.text_input if x.label == "كلمة السر"][0].input(db.password)
    _btn(t, "دخول").click().run()
    assert "تبديل الحساب" in _labels(t) and "تسجيل الخروج" in _labels(t) and "إنهاء التجربة" not in _labels(t)
    _btn(t, "تبديل الحساب").click().run()
    assert any("سُجّل خروجك" in i.value for i in t.info)
    assert [b.label for b in t.button if b.label.startswith("جرّب")] == LABELS


def test_UT8_switch_role_keeps_the_same_space(tmp_path):
    db = _db(tmp_path)
    db.setup_cycle()
    at = _start(db)
    first = at.session_state["session"]
    [b for b in at.button if b.key == "switch_pharmacist"][0].click().run()
    assert not at.exception, at.exception
    now = at.session_state["session"]
    assert now.role == "pharmacist" and now.space_id == first.space_id
    assert any("الصيدلي السريري" in s.value for s in at.success)
    # قائمة المراجعة تعرض وصفة السيناريو التي تنتظر الصيدلي
    assert any("قائمة المراجعة" in m.value for m in at.markdown)


def test_UT9_end_trial_revokes_token_and_returns_to_login(tmp_path):
    from hc import patients as P
    from hc.errors import PermissionDenied
    import pytest
    db = _db(tmp_path)
    db.setup_cycle()
    at = _start(db)
    old = at.session_state["session"]
    _btn(at, "إنهاء التجربة").click().run()
    assert any("أُلغيت مساحتها" in i.value for i in at.info)
    with db.admin.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM trial_space_revocations WHERE space_id = :i"),
                         {"i": old.space_id}).scalar_one() == 1
    with pytest.raises(PermissionDenied) as ei:  # أي طلب لاحق بالرمز نفسه مرفوض
        P.list_patients(db.app, old)
    assert ei.value.code == "trial_space_ended"


def test_UT10_space_ended_elsewhere_sends_user_to_login(tmp_path):
    from hc.auth import end_trial
    db = _db(tmp_path)
    db.setup_cycle()
    at = _start(db)
    end_trial(db.app, at.session_state["session"])  # مثلًا: انتهت المدة أو أُنهيت من تبويب آخر
    [r for r in at.radio if r.label == "القسم"][0].set_value("إضافة مريض").run()  # أول تفاعل بعد الإلغاء
    assert not at.exception, at.exception
    assert any("انتهت هذه التجربة" in i.value for i in at.info)
    assert [b.label for b in at.button if b.label.startswith("جرّب")] == LABELS


def test_UT11_two_visitors_see_only_their_own_patients(tmp_path):
    db = _db(tmp_path)
    db.setup_cycle()
    v1, v2 = _start(db), _start(db)
    s1, s2 = v1.session_state["session"], v2.session_state["session"]
    assert s1.space_id != s2.space_id
    def mrns(at):  # السجل صار أسطرًا بزر «فتح الملف» بدل جدول بيانات
        import re
        return set(re.findall(r"HC-\d{4}", " ".join(m.value for m in at.markdown if 'class="hc-pt-row"' in m.value)))
    assert mrns(v1) == {"HC-0001", "HC-0002", "HC-0003", "HC-0004"}
    assert mrns(v2) == {"HC-0005", "HC-0006", "HC-0007", "HC-0008"}
