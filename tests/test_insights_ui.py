"""واجهة الصفحات المضافة (Streamlit AppTest على SQLite): لوحة المؤشرات، وسجل التنبيهات، وسجل التدقيق،
والقواعد وحسابي — لكل دور داخل مساحة تجربة، دون أخطاء، وبالنصوص العربية، ومع إخفاء سجل التنبيهات
عن موظف التسجيل. الصفحات القديمة لكل دور ما زالت أول خيارات التنقل وبترتيبها نفسه."""
from __future__ import annotations

import pytest

from hc.ui import doctor, insights, nurse, pharmacist, registration
from test_app_ui_trial import _app, _btn, _db

ROLE_BTN = {"registration": "جرّب كموظف تسجيل", "doctor": "جرّب كطبيب", "pharmacist": "جرّب كصيدلي",
            "nurse": "جرّب كممرض"}
MODULES = {"registration": registration, "doctor": doctor, "pharmacist": pharmacist, "nurse": nurse}


def _nav(at):
    return [r for r in at.radio if r.label == "القسم"][0]


def _text(at) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption] + [m.label for m in at.metric]
    parts += [b.label for b in at.button] + [s.value for s in at.success] + [i.value for i in at.info]
    return "\n".join(str(p) for p in parts)


@pytest.mark.parametrize("role", list(ROLE_BTN))
def test_UI1_new_pages_render_for_each_role(tmp_path, role):
    db = _db(tmp_path)
    at = _app(db).run()
    _btn(at, ROLE_BTN[role]).click().run()
    assert not at.exception
    nav = _nav(at)
    old = MODULES[role].PAGES
    assert nav.options[:len(old)] == old                          # الصفحات القديمة كما هي وبترتيبها
    assert nav.options[len(old):] == insights.pages_for(role)
    assert (insights.ALERTS in nav.options) == (role != "registration")

    nav.set_value(insights.DASHBOARD).run()
    assert not at.exception
    txt = _text(at)
    assert "المرضى" in txt and "محصورة في نطاقك" in txt
    if role != "registration":
        assert "تنبيهات حرجة" in txt and "محاولات توثيق مُنعت" in txt
        assert any(b.label == "تنزيل التقرير (CSV)" for b in at.get("download_button"))
        assert any("hc-bars" in m.value for m in at.markdown)         # الرسوم البيانية ظاهرة

    if role != "registration":
        _nav(at).set_value(insights.ALERTS).run()
        assert not at.exception and at.dataframe

    _nav(at).set_value(insights.AUDIT).run()
    assert not at.exception and at.dataframe
    _btn(at, "تحقّق من سلامة سلسلة السجل").click().run()
    assert not at.exception
    assert any("السلسلة سليمة" in s.value for s in at.success)
    assert not any("سطرًا" in s.value for s in at.success)          # العدد الكلي لا يظهر للزائر

    _nav(at).set_value(insights.RULES).run()
    assert not at.exception
    txt = _text(at)
    assert "القواعد الفعّالة" in txt and "حساب تجريبي داخل مساحة خاصة" in txt
    assert "غياب التنبيه لا يعني أن الدواء آمن سريريًا" in txt


def test_UI2_role_switch_keeps_new_pages_scoped(tmp_path):
    db = _db(tmp_path)
    at = _app(db).run()
    _btn(at, ROLE_BTN["pharmacist"]).click().run()
    _nav(at).set_value(insights.DASHBOARD).run()
    m = {x.label: x.value for x in at.metric}
    assert m["المرضى"] == "4"                                     # مرضى المساحة المزروعون فقط
    [b for b in at.button if b.key == "switch_nurse"][0].click().run()   # تبديل الدور داخل المساحة نفسها
    assert not at.exception
    _nav(at).set_value(insights.DASHBOARD).run()
    assert {x.label: x.value for x in at.metric}["المرضى"] == "4"
