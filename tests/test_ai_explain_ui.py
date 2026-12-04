"""واجهة «اشرح لي هذا التنبيه» (Streamlit AppTest على SQLite).

- بلا مفتاح: لا زر، بل ملاحظة «غير مفعّل»، وباقي الشاشة كما هو.
- مع مفتاح (قيمة وهمية) ونموذج وهمي للاختبار: الزر يظهر للصيدلي تحت التنبيه، وللممرض تحت رسالة المنع، وللطبيب
  في تفاصيل الوصفة. المخرج الوهمي يُوسَم «نموذج وهمي للاختبار — ليس ذكاءً اصطناعيًا».
- فشل الخدمة: يظهر نص القاعدة الأصلي موسومًا بأنه ليس شرحًا من الذكاء الاصطناعي، والقرارات متاحة كما هي.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from hc import ai_explain as AX
from test_ai_explain import FakeModel
from hc.trial import SYNTHETIC_NAMES
from test_app_ui_trial import _app, _btn, _db

DUMMY_KEY = "gsk_test-not-a-real-key-" + "x" * 20
DUMMY_MODEL = "test-org/test-model"


def _nav(at, page):
    [r for r in at.radio if r.label == "القسم"][0].set_value(page).run()


def _md(at) -> str:
    return "\n".join(str(m.value) for m in at.markdown) + "\n".join(str(c.value) for c in at.caption)


@pytest.fixture
def fake(monkeypatch):
    AX.clear_cache()
    holder = {"m": FakeModel()}
    monkeypatch.setattr(AX, "make_client", lambda cfg: holder["m"] if cfg.ai_api_key else None)
    yield holder
    AX.clear_cache()


def _pharmacist(tmp_path, key=True):
    db = _db(tmp_path)
    at = _app(db)
    if key:
        at.secrets["HC_TEST_GROQ_API_KEY"] = DUMMY_KEY
        at.secrets["HC_TEST_GROQ_MODEL"] = DUMMY_MODEL
    at.run()
    _btn(at, "جرّب كصيدلي").click().run()
    _nav(at, "قائمة المراجعة")
    return at


def test_UIA1_without_key_feature_disabled_and_page_unchanged(tmp_path, fake):
    at = _pharmacist(tmp_path, key=False)
    assert not at.exception
    assert not [b for b in at.button if b.label == "اشرح لي هذا التنبيه"]
    assert "غير مفعّل في هذه النسخة" in _md(at)
    assert [b for b in at.button if b.label == "إعادة للطبيب"]          # القرار متاح كما هو
    assert fake["m"].calls == []


def test_UIA2_pharmacist_explains_and_label_is_honest_for_fake(tmp_path, fake):
    at = _pharmacist(tmp_path)
    btns = [b for b in at.button if b.label == "اشرح لي هذا التنبيه"]
    assert btns
    btns[0].click().run()
    assert not at.exception
    txt = _md(at)
    assert "مخرج نموذج وهمي للاختبار فقط — ليس ذكاءً اصطناعيًا" in txt
    assert "المزوّد: Groq" not in txt and "شرح مولَّد بالذكاء الاصطناعي" not in txt   # لا يُوسَم الوهمي ذكاءً اصطناعيًا
    assert "لماذا ظهر التنبيه" in txt and len(fake["m"].calls) == 1


def test_UIA3_service_failure_shows_rule_text_and_decisions_remain(tmp_path, fake):
    fake["m"].fail = True
    at = _pharmacist(tmp_path)
    [b for b in at.button if b.label == "اشرح لي هذا التنبيه"][0].click().run()
    assert not at.exception
    txt = _md(at)
    assert "تعذّر الاتصال بخدمة الذكاء الاصطناعي" in txt and "ليس شرحًا من الذكاء الاصطناعي" in txt
    assert "نص القاعدة" in txt
    assert [b for b in at.button if b.label == "إعادة للطبيب"]


def test_UIA4_nurse_and_doctor_see_button_where_alerts_are(tmp_path, fake):
    db = _db(tmp_path)
    at = _app(db)
    at.secrets["HC_TEST_GROQ_API_KEY"] = DUMMY_KEY
    at.secrets["HC_TEST_GROQ_MODEL"] = DUMMY_MODEL
    at.run()
    _btn(at, "جرّب كممرض").click().run()
    _nav(at, "جدول الإعطاء")
    with db.admin.engine.connect() as c:   # أول جرعة من الوصفة المعتمدة لفهد (سيناريو المنع)
        dose_id = c.execute(text(
            "SELECT d.id FROM scheduled_doses d JOIN prescriptions rx ON rx.id = d.prescription_id"
            " JOIN patients p ON p.id = rx.patient_id WHERE p.full_name = :n AND rx.status = 'approved'"
            " ORDER BY d.dose_number LIMIT 1"), {"n": SYNTHETIC_NAMES[3]}).scalar_one()
    [s for s in at.selectbox if s.label == "اختر الجرعة للتحقق والتوثيق"][0].set_value(dose_id).run()
    assert not at.exception
    assert "يُمنع توثيق الإعطاء الآن" in _md(at)
    nb = [b for b in at.button if b.label == "اشرح لي هذا التنبيه"]
    assert nb
    nb[0].click().run()
    assert not at.exception and "مخرج نموذج وهمي للاختبار فقط" in _md(at)
    # المنع ما زال ظاهرًا بعد الشرح
    assert "يُمنع توثيق الإعطاء الآن" in _md(at)
    # الطبيب: تفاصيل الوصفة في «وصفاتي»
    [b for b in at.button if b.key == "switch_doctor"][0].click().run()
    _nav(at, "وصفاتي")
    assert not at.exception
    assert [b for b in at.button if b.label == "اشرح لي هذا التنبيه"]



def test_UIA5_unexpected_error_in_feature_does_not_break_page(tmp_path, fake, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("unexpected internal error with details")
    monkeypatch.setattr(AX, "explain", boom)
    at = _pharmacist(tmp_path)
    [b for b in at.button if b.label == "اشرح لي هذا التنبيه"][0].click().run()
    assert not at.exception                                              # الصفحة لم تسقط
    txt = _md(at)
    assert "تعذّر الشرح الآلي الآن" in txt and "unexpected internal error" not in txt   # لا تفاصيل داخلية
    assert [b for b in at.button if b.label == "إعادة للطبيب"]          # القرارات متاحة


def test_UIA6_real_client_label_names_groq_and_model(tmp_path, monkeypatch):
    """مكتبة groq الحقيقية بناقل وهمي (بلا شبكة): الوسم يذكر المزوّد والنموذج الفعليين، ولا يذكر Claude/Anthropic."""
    import json as _json

    import groq_mock as GM
    AX.clear_cache()

    def chat(req):
        code = _json.loads(req.content)["messages"][1]["content"].split('"الرمز": "')[1].split('"')[0]
        return GM.httpx.Response(200, json=GM.chat_body(
            f"لماذا ظهر التنبيه:\nأطلقت القاعدة {code} هذا التنبيه.\nماذا يمنع النظام الآن:\nيتبع النظام سياسة القاعدة.\n"
            "الخطوة التالية في سير العمل:\nيقرر الصيدلي السريري."))
    client = GM.real_client(GM.router(chat=chat), model=DUMMY_MODEL)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client if cfg.ai_api_key else None)
    at = _pharmacist(tmp_path)
    [b for b in at.button if b.label == "اشرح لي هذا التنبيه"][0].click().run()
    assert not at.exception
    txt = _md(at)
    assert f"المزوّد: Groq، النموذج: {DUMMY_MODEL}" in txt and "تفسيري فقط" in txt
    assert "Claude" not in txt and "Anthropic" not in txt
    AX.clear_cache()


def test_UIA7_provider_429_shows_rule_text_and_decisions_remain(tmp_path, monkeypatch):
    import groq_mock as GM
    AX.clear_cache()
    client = GM.real_client(GM.router(chat=GM.err(429, "rate_limit_exceeded")), model=DUMMY_MODEL)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client if cfg.ai_api_key else None)
    at = _pharmacist(tmp_path)
    [b for b in at.button if b.label == "اشرح لي هذا التنبيه"][0].click().run()
    assert not at.exception
    txt = _md(at)
    assert "بلغت الخدمة المجانية للمزوّد حدها الآن" in txt and "ليس شرحًا من الذكاء الاصطناعي" in txt
    assert [b for b in at.button if b.label == "إعادة للطبيب"]
    AX.clear_cache()
