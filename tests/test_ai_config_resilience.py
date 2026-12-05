"""مرونة إعدادات «اشرح لي هذا التنبيه»: خلل في مفتاح Groq أو اسم النموذج يعطّل الميزة وحدها ولا يوقف التطبيق.

الحالات: مفتاح مفقود، فارغ، بصيغة خاطئة (ومنها مسافات زائدة، وقيمة TOML غير نصية، ومفتاح مزوّد آخر)، صحيح؛
نموذج مفقود، فارغ، بصيغة خاطئة، وغير متاح في حساب المزوّد. في كل حالة:
- لا ConfigError، والتطبيق يعمل (AppTest: لا «لا يمكن تشغيل التطبيق»، والصفحات والقرارات متاحة).
- رسالة واضحة بأن الميزة غير مفعّلة وسببها، دون أي جزء من المفتاح، لا في الواجهة ولا في السجلات.
لا اتصال بالشبكة: النموذج غير المتاح يُحاكى بمكتبة groq الحقيقية وناقل HTTP وهمي.
"""
from __future__ import annotations

import logging
import secrets

import pytest

import groq_mock as GM
from hc import ai_explain as AX
from hc import prescriptions as RX
from hc import review as RV
from hc.config import AI_DISABLED_REASONS, load_config
from test_ai_explain import Cfg
from test_ai_explain_ui import DUMMY_MODEL, _md, _nav
from test_app_ui_trial import _app, _btn, _db
from test_block_scenario import Visitor, demo  # noqa: F401

BASE = {"HC_ENV": "test", "HC_TEST_DATABASE_URL": "sqlite:///x.db", "HC_TEST_AUDIT_HMAC_KEY": "k" * 40,
        "HC_DISPLAY_TZ": "Asia/Riyadh"}
SENT = "gsk_SENTINEL" + secrets.token_hex(16)           # مفتاح صالح الشكل بقيمة مميزة لتتبع أي تسرّب
SENT_TAIL = SENT[-12:]

KEY_CASES = {   # اسم الحالة: (قيمة المفتاح أو None للغياب، السبب المتوقع)
    "missing": (None, "key_missing"),
    "empty": ("", "key_empty"),
    "blank": ("   ", "key_empty"),
    "leading_space": (" " + SENT, "key_whitespace"),
    "trailing_space": (SENT + " ", "key_whitespace"),
    "trailing_newline": (SENT + "\n", "key_whitespace"),
    "inner_space": (SENT[:10] + " " + SENT[10:], "key_whitespace"),
    "other_provider": ("sk-ant-" + SENT_TAIL * 3, "key_bad_format"),
    "no_prefix": (SENT[4:], "key_bad_format"),
    "too_short": ("gsk_abc", "key_bad_format"),
    "quotes_inside": ('"' + SENT + '"', "key_bad_format"),
    "non_string": (12345678901234567890, "key_bad_format"),
}
MODEL_CASES = {
    "missing": (None, "model_missing"),
    "empty": ("", "model_empty"),
    "whitespace": ("org/model x", "model_whitespace"),
    "trailing_space": ("org/model ", "model_whitespace"),
    "bad_chars": ("org/model;rm", "model_bad_format"),
    "non_string": (42, "model_bad_format"),
}


def _cfg(key, model="org/model-x"):
    src = dict(BASE)
    if key is not None:
        src["HC_TEST_GROQ_API_KEY"] = key
    if model is not None:
        src["HC_TEST_GROQ_MODEL"] = model
    return load_config(src)


def _no_secret(text: str) -> None:
    assert SENT not in text and SENT_TAIL not in text and SENT[4:16] not in text


# ---------------------------------------------------------------- مستوى الإعدادات

@pytest.mark.parametrize("case", list(KEY_CASES))
def test_R1_bad_or_missing_key_disables_feature_only(case, caplog):
    raw, reason = KEY_CASES[case]
    with caplog.at_level(logging.DEBUG):
        cfg = _cfg(raw)                                   # لا ConfigError
    assert cfg.ai_api_key is None and cfg.ai_model is None and cfg.ai_disabled_reason == reason
    assert reason in AI_DISABLED_REASONS
    assert cfg.database_url and cfg.audit_hmac_key                         # باقي الإعدادات سليمة
    assert AX.make_client(cfg) is None
    msg = AX.disabled_message(cfg)
    assert "غير مفعّل" in msg and "التطبيق يعمل كما هو" in msg
    for t in (msg, repr(cfg), str(cfg), caplog.text):
        _no_secret(t)
    if case != "missing":                                 # خلل إعداد يُسجَّل برمز السبب فقط
        assert f"ai explain disabled by configuration: {reason}" in caplog.text


def test_R2_valid_key_and_model_enable_feature():
    cfg = _cfg(SENT, "openai/gpt-oss-120b")
    assert cfg.ai_api_key == SENT and cfg.ai_model == "openai/gpt-oss-120b" and cfg.ai_disabled_reason is None
    _no_secret(repr(cfg))
    c = AX.make_client(cfg)                                # إنشاء العميل لا يتصل بالشبكة
    assert isinstance(c, AX.GroqClient) and c.model == "openai/gpt-oss-120b"
    AX.clear_cache()


@pytest.mark.parametrize("case", list(MODEL_CASES))
def test_R3_bad_or_missing_model_disables_feature_only(case):
    raw, reason = MODEL_CASES[case]
    cfg = _cfg(SENT, raw)
    assert cfg.ai_api_key is None and cfg.ai_model is None and cfg.ai_disabled_reason == reason
    assert AX.make_client(cfg) is None
    _no_secret(repr(cfg) + AX.disabled_message(cfg))


def test_R4_legacy_anthropic_names_ignored_without_error():
    cfg = load_config(BASE | {"HC_TEST_AI_API_KEY": "sk-ant-" + "a" * 40, "HC_TEST_AI_MODEL": "x"})
    assert cfg.ai_api_key is None and cfg.ai_disabled_reason == "key_missing"


def test_R5_explain_with_disabled_config_raises_unavailable_with_reason(demo):
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    before = (len(demo.audit_rows(action="ai.explain")), len(demo.audit_rows(action="ai.explain_result")))
    for raw, reason in (("", "key_empty"), (" " + SENT, "key_whitespace"), ("sk-ant-" + "b" * 40, "key_bad_format")):
        cfg = _cfg(raw)
        with pytest.raises(AX.ExplainUnavailable) as ei:
            AX.explain(demo.app, v.ph, cfg, crit["id"])
        assert AX.disabled_reason_text(reason, "Groq") in str(ei.value)
        _no_secret(str(ei.value))
    after = (len(demo.audit_rows(action="ai.explain")), len(demo.audit_rows(action="ai.explain_result")))
    assert after == before                                  # لا حجز ولا نتيجة: لم يُحاوَل أي طلب
    RV.return_to_doctor(demo.app, v.ph, v.rx_new["id"], note="سير العمل مستمر")   # القرار متاح كما هو


# ---------------------------------------------------------------- نموذج غير متاح في حساب المزوّد

def test_R6_model_unavailable_disables_feature_without_requests_or_quota(demo, monkeypatch):
    AX.clear_cache()
    seen = []
    listing = lambda r: GM.httpx.Response(200, json=GM.models_body(GM.model_body("other/model")))  # noqa: E731
    client = GM.real_client(GM.router(models=listing, seen=seen))
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    r1 = AX.explain(demo.app, v.ph, Cfg, crit["id"])
    assert r1.source == "rule_text" and r1.reason == "model_unavailable" and crit["code"] in r1.text
    assert [x["method"] for x in seen] == ["GET"]                       # قائمة النماذج فقط، بلا محادثة
    reserved = len(demo.audit_rows(action="ai.explain"))
    for _ in range(3):                                                  # الضغطات التالية: لا شبكة ولا حجز
        r = AX.explain(demo.app, v.nu, Cfg, crit["id"], view_rx_id=v.rx_old["id"])
        assert r.reason == "model_unavailable"
    assert len(seen) == 1 and len(demo.audit_rows(action="ai.explain")) == reserved
    with pytest.raises(Exception):
        v.give()                                                        # منع «أُعطيت» باقٍ
    after = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["id"] == crit["id"]][0]
    assert after["state"] == crit["state"]
    # بعد انقضاء مهلة التوقف يُعاد التحقق من الحساب مرة واحدة
    client._unavailable_until = 0.0
    AX.explain(demo.app, v.ph, Cfg, crit["id"])
    assert [x["method"] for x in seen] == ["GET", "GET"]
    AX.clear_cache()


# ---------------------------------------------------------------- التطبيق كاملًا (AppTest)

def _pharmacist_with(tmp_path, secrets_extra: dict):
    db = _db(tmp_path)
    at = _app(db)
    for k, v in secrets_extra.items():
        at.secrets[k] = v
    at.run()
    return at


APP_CASES = {   # الحالة: (أسرار إضافية، نص السبب المتوقع أو None إن كانت الميزة مفعّلة)
    "key_missing": ({}, AX.disabled_reason_text("key_missing", "Groq")),
    "key_empty": ({"HC_TEST_GROQ_API_KEY": "", "HC_TEST_GROQ_MODEL": DUMMY_MODEL}, AX.disabled_reason_text("key_empty", "Groq")),
    "key_spaces": ({"HC_TEST_GROQ_API_KEY": SENT + "  ", "HC_TEST_GROQ_MODEL": DUMMY_MODEL},
                   AX.disabled_reason_text("key_whitespace", "Groq")),
    "key_bad_format": ({"HC_TEST_GROQ_API_KEY": "sk-ant-" + SENT_TAIL * 3, "HC_TEST_GROQ_MODEL": DUMMY_MODEL},
                       AX.disabled_reason_text("key_bad_format", "Groq")),
    "key_non_string": ({"HC_TEST_GROQ_API_KEY": 123456789, "HC_TEST_GROQ_MODEL": DUMMY_MODEL},
                       AX.disabled_reason_text("key_bad_format", "Groq")),
    "model_missing": ({"HC_TEST_GROQ_API_KEY": SENT}, AX.disabled_reason_text("model_missing", "Groq")),
    "model_bad": ({"HC_TEST_GROQ_API_KEY": SENT, "HC_TEST_GROQ_MODEL": "a b"}, AX.disabled_reason_text("model_whitespace", "Groq")),
    "valid": ({"HC_TEST_GROQ_API_KEY": SENT, "HC_TEST_GROQ_MODEL": DUMMY_MODEL}, None),
}


@pytest.mark.parametrize("case", list(APP_CASES))
def test_R7_app_keeps_running_for_every_config_case(tmp_path, case, monkeypatch):
    AX.clear_cache()
    # لا شبكة: الواجهة لا تنشئ عميلًا إلا عند الضغط، وهذا الاختبار لا يضغط زر الشرح
    monkeypatch.setattr(AX, "make_client", lambda cfg: GM.real_client(GM.router(), key=cfg.ai_api_key,
                                                                       model=cfg.ai_model) if cfg.ai_api_key else None)
    extra, expected = APP_CASES[case]
    at = _pharmacist_with(tmp_path, extra)
    assert not at.exception
    assert "لا يمكن تشغيل التطبيق" not in "\n".join(str(e.value) for e in at.error)
    _btn(at, "جرّب كصيدلي").click().run()                             # الدخول وسير العمل يعملان
    _nav(at, "قائمة المراجعة")
    assert not at.exception
    assert [b for b in at.button if b.label == "إعادة للطبيب"]          # قرارات الصيدلي متاحة كما هي
    page = _md(at) + "\n".join(str(e.value) for e in at.error)
    _no_secret(page)
    explain_btns = [b for b in at.button if b.label == "اشرح لي هذا التنبيه"]
    if expected is None:
        assert explain_btns and "غير مفعّل" not in _md(at)
    else:
        assert not explain_btns
        assert "غير مفعّل في هذه النسخة" in page and expected in page
    AX.clear_cache()


def test_R8_app_model_unavailable_shows_reason_and_decisions_remain(tmp_path, monkeypatch):
    AX.clear_cache()
    listing = lambda r: GM.httpx.Response(200, json=GM.models_body(GM.model_body("other/model")))  # noqa: E731
    client = GM.real_client(GM.router(models=listing), key=SENT, model=DUMMY_MODEL)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client if cfg.ai_api_key else None)
    at = _pharmacist_with(tmp_path, {"HC_TEST_GROQ_API_KEY": SENT, "HC_TEST_GROQ_MODEL": DUMMY_MODEL})
    _btn(at, "جرّب كصيدلي").click().run()
    _nav(at, "قائمة المراجعة")
    [b for b in at.button if b.label == "اشرح لي هذا التنبيه"][0].click().run()
    assert not at.exception
    txt = _md(at)
    assert "النموذج المحدد غير متاح في حساب المزوّد" in txt and "ليس شرحًا من الذكاء الاصطناعي" in txt
    assert [b for b in at.button if b.label == "إعادة للطبيب"]
    _no_secret(txt)
    AX.clear_cache()
