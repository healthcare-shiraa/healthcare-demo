"""الواجهة ثنائية اللغة عبر Streamlit AppTest (SQLite).

- العربية افتراضيًا، وزر التبديل يعمل في الاتجاهين، والاتجاه RTL/LTR يتبع اللغة.
- الاختيار يبقى عبر التنقل والخروج، ويُحمَل في رابط الصفحة (?lang=en) فيبقى بعد إعادة التحميل وفي الجلسة الجديدة.
- مسح كامل للواجهة الإنجليزية: كل الأدوار الأربعة وكل صفحاتها. لا نص عربي إلا الاستثناءات الموثقة:
  أسماء المرضى والأدوية والحساسيات الاصطناعية (بيانات)، وتفاصيل سجل التدقيق المحفوظة كما سُجّلت.
- «اشرح لي هذا التنبيه» بالإنجليزية: مخرج إنجليزي، ونص القاعدة الإنجليزي عند الفشل، والقرارات متاحة.
"""
from __future__ import annotations

import json
import re

import pytest

from hc import ai_explain as AX
from hc.i18n import set_lang, tr
from i18n_scan import align_widgets, arabic_leftovers, data_whitelist, rendered_text
from test_app_ui_trial import _app, _btn, _db

AR = re.compile(r"[؀-ۿ]")
DUMMY_KEY = "gsk_test-not-a-real-key-" + "x" * 20


@pytest.fixture(autouse=True)
def _arabic_after():
    yield
    set_lang("ar")
    AX.clear_cache()


def en(s: str) -> str:
    set_lang("en")
    return tr(s)


def _css(at) -> str:
    return "\n".join(str(m.value) for m in at.markdown if "<style>" in str(m.value))


def _qp(at):
    v = at.query_params.get("lang")
    return v[0] if isinstance(v, list) else v


def _section(at, lang):
    return [r for r in at.radio if r.label == ("Section" if lang == "en" else "القسم")][0]


def test_L1_default_arabic_rtl_and_toggle_both_ways(tmp_path):
    db = _db(tmp_path)
    at = _app(db)
    at.run()
    assert not at.exception
    assert at.session_state["lang"] == "ar" and _qp(at) == "ar"
    assert "direction: rtl" in _css(at)
    assert [b.label for b in at.button if b.label.startswith("جرّب")]
    _btn(at, "English").click().run()                         # الزر يعرض اسم اللغة الأخرى بلغتها
    assert not at.exception
    assert at.session_state["lang"] == "en" and _qp(at) == "en"
    css = _css(at)
    assert "direction: ltr" in css and "direction: rtl" not in css
    assert _btn(at, en("جرّب كصيدلي")).label == "Try as pharmacist"
    assert not [b for b in at.button if AR.search(b.label) and b.label != "العربية"]
    _btn(at, "العربية").click().run()
    assert at.session_state["lang"] == "ar" and _qp(at) == "ar" and "direction: rtl" in _css(at)
    assert [b for b in at.button if b.label == "جرّب كصيدلي"]


def test_L2_choice_persists_across_navigation_logout_and_new_session(tmp_path):
    db = _db(tmp_path)
    at = _app(db)
    at.query_params["lang"] = "en"                            # رابط محفوظ أو إعادة تحميل الصفحة
    at.run()
    assert at.session_state["lang"] == "en"
    _btn(at, en("جرّب كممرض")).click().run()
    assert not at.exception and _qp(at) == "en"
    nav = _section(at, "en")
    for opt in list(nav.options):
        align_widgets(at)
        _section(at, "en").set_value(opt).run()
        assert not at.exception, (opt, at.exception)
        assert at.session_state["lang"] == "en" and "direction: ltr" in _css(at)
    # تبديل اللغة من داخل التطبيق ثم العودة: الصفحة والجلسة كما هما
    who = at.session_state["session"]
    align_widgets(at, "en")
    _btn(at, "العربية").click().run()
    assert at.session_state["session"] == who and _section(at, "ar")
    align_widgets(at, "ar")
    _btn(at, "English").click().run()
    assert at.session_state["session"] == who
    align_widgets(at, "en")
    _btn(at, en("إنهاء التجربة")).click().run()                 # الخروج لا يعيد اللغة إلى العربية
    assert not at.exception and at.session_state["lang"] == "en" and _qp(at) == "en"
    assert any(i.value.startswith("Your trial has ended") for i in at.info)
    fresh = _app(db)                                          # جلسة جديدة بلا رابط: العربية الافتراضية
    fresh.run()
    assert fresh.session_state["lang"] == "ar"
    bad = _app(db)
    bad.query_params["lang"] = "xx<script>"                   # قيمة غير معروفة لا تكسر الصفحة
    bad.run()
    assert not bad.exception and bad.session_state["lang"] == "ar" and _qp(bad) == "ar"


ROLES = [("registration", "جرّب كموظف تسجيل"), ("doctor", "جرّب كطبيب"), ("pharmacist", "جرّب كصيدلي"),
         ("nurse", "جرّب كممرض")]


def _documented_exception(where: str, frag: str, wl: set[str]) -> bool:
    if where.endswith("/Audit log"):                          # تفاصيل السجل تُعرض كما حُفظت (بالعربية)
        return True
    return bool(re.fullmatch(r"دواء-اختبار-[؀-ۿ]+", frag))   # اسم دواء اصطناعي ضمن شرط قاعدة


@pytest.mark.parametrize("role,label", ROLES)
def test_L3_english_scan_every_page_of_every_role(tmp_path, role, label):
    db = _db(tmp_path)
    at = _app(db)
    at.session_state["lang"] = "en"
    at.run()
    wl = data_whitelist(db)
    left = {f: "login" for f in arabic_leftovers(rendered_text(at), wl)}
    _btn(at, en(label)).click().run()
    assert not at.exception, at.exception
    wl = data_whitelist(db)
    pages = list(_section(at, "en").options)
    assert len(pages) >= 5 and not [p for p in pages if AR.search(p)]
    for opt in pages:
        align_widgets(at)
        _section(at, "en").set_value(opt).run()
        assert not at.exception, (opt, at.exception)
        for f in arabic_leftovers(rendered_text(at), wl):
            left.setdefault(f, f"{role}/{opt}")
        for b in [b for b in at.button if b.label == "Verify the integrity of the log chain"]:
            align_widgets(at)
            b.click().run()
            assert not at.exception
            for f in arabic_leftovers(rendered_text(at), wl):
                left.setdefault(f, f"{role}/{opt}")
    unexpected = {f: w for f, w in left.items() if not _documented_exception(w, f, wl)}
    assert not unexpected, unexpected


class EnglishFake:
    is_real = False
    model = "fake-test-model"

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def complete(self, system, user):
        self.calls.append((system, user))
        if self.fail:
            raise TimeoutError("simulated outage")
        code = json.loads(user.split("\n", 1)[1])["rule"]["code"]
        return (f"Why this alert appeared:\nRule {code} triggered this alert according to the fields.\n"
                "What the system blocks now:\nThe system follows the rule policy.\n"
                "Next workflow step:\nThe clinical pharmacist decides in the system.")


@pytest.mark.parametrize("fail", [False, True])
def test_L4_explain_in_english_and_english_fallback(tmp_path, monkeypatch, fail):
    AX.clear_cache()
    model = EnglishFake(fail=fail)
    monkeypatch.setattr(AX, "make_client", lambda cfg: model if cfg.ai_api_key else None)
    db = _db(tmp_path)
    at = _app(db)
    at.secrets["HC_TEST_GROQ_API_KEY"] = DUMMY_KEY
    at.secrets["HC_TEST_GROQ_MODEL"] = "test-org/test-model"
    at.session_state["lang"] = "en"
    at.run()
    _btn(at, en("جرّب كصيدلي")).click().run()
    align_widgets(at)
    _section(at, "en").set_value(en("قائمة المراجعة")).run()
    btns = [b for b in at.button if b.label == en("اشرح لي هذا التنبيه")]
    assert btns and btns[0].label == "Explain this alert"
    btns[0].click().run()
    assert not at.exception, at.exception
    txt = "\n".join(str(m.value) for m in at.markdown) + "\n".join(str(c.value) for c in at.caption)
    system, user = model.calls[0]
    assert system.startswith("You are") and '"rule"' in user and not AR.search(user)
    if fail:
        assert re.search(r"Rule text [A-Z]-R\d+: ", txt) and "Resolution policy:" in txt and "(not an AI explanation)" in txt
        assert "لماذا" not in txt
    else:
        assert "Why this alert appeared" in txt and "fake test model" in txt.lower()
    assert [b for b in at.button if b.label == en("إعادة للطبيب")]     # القرار متاح كما هو
