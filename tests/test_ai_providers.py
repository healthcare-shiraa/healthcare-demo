"""طبقة مزودي الذكاء الاصطناعي (Groq وAnthropic Claude) والشرح بلغة الواجهة.

- اختيار المزوّد من الإعدادات، ومفتاح ونموذج مستقلان لكل مزوّد، وتعطيل الذكاء الاصطناعي كليًا.
- مزوّد Anthropic عبر مكتبته الرسمية حتى HTTP بناقل وهمي (لا شبكة ولا مفتاح حقيقي): شكل الطلب، والأعطال
  (429، 404، 400، مهلة، انقطاع) ترجع إلى نص القاعدة دون تغيير أي قرار، والمفتاح لا يتسرب.
- الشرح بالإنجليزية: مدخلات إنجليزية بلا بيانات مرضى ولا أسماء، ومدقق إنجليزي، ونص رجوع إنجليزي، ولا تغيير في
  قاعدة البيانات. والمسار العربي كما هو (اختبارات test_ai_explain*.py).
لا يدّعي أي اختبار هنا نجاح اتصال حقيقي بأي مزوّد.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import time

import pytest
from sqlalchemy import text

import anthropic_mock as AM
import groq_mock as GM
from hc import administration as AD
from hc import ai_explain as AX
from hc import prescriptions as RX
from hc.audit import verify_chain
from hc.config import load_config
from hc.i18n import set_lang
from test_ai_explain import TABLES, _counts, seven  # noqa: F401
from test_block_scenario import Visitor, demo  # noqa: F401

BASE = {"HC_ENV": "test", "HC_TEST_DATABASE_URL": "sqlite:///x.db", "HC_TEST_AUDIT_HMAC_KEY": "k" * 40,
        "HC_DISPLAY_TZ": "Asia/Riyadh"}
GSK = "gsk_" + "g" * 40
SKA = "sk-ant-" + "a" * 40


@pytest.fixture(autouse=True)
def _arabic_after():
    yield
    set_lang("ar")
    AX.clear_cache()


# ---------------------------------------------------------------- الإعدادات

@pytest.mark.parametrize("extra,provider,key,model,reason", [
    ({}, "Groq", None, None, "key_missing"),                                         # الافتراضي groq
    ({"HC_TEST_GROQ_API_KEY": GSK, "HC_TEST_GROQ_MODEL": "qwen/qwen3.8-27b"}, "Groq", GSK, "qwen/qwen3.8-27b", None),
    ({"HC_TEST_AI_PROVIDER": "groq", "HC_TEST_GROQ_API_KEY": GSK, "HC_TEST_GROQ_MODEL": "m"}, "Groq", GSK, "m", None),
    ({"HC_TEST_AI_PROVIDER": "Anthropic", "HC_TEST_ANTHROPIC_API_KEY": SKA,
      "HC_TEST_ANTHROPIC_MODEL": "claude-haiku-5-5"}, "Anthropic", SKA, "claude-haiku-5-5", None),
    # مفتاح كل مزوّد يُقرأ من اسمه فقط: مفاتيح Groq لا تُستخدم مع Anthropic
    ({"HC_TEST_AI_PROVIDER": "anthropic", "HC_TEST_GROQ_API_KEY": GSK, "HC_TEST_GROQ_MODEL": "m"},
     "Anthropic", None, None, "key_missing"),
    # مفتاح مزوّد آخر في متغير المزوّد المختار يُرفض قبل أي إرسال
    ({"HC_TEST_AI_PROVIDER": "anthropic", "HC_TEST_ANTHROPIC_API_KEY": GSK, "HC_TEST_ANTHROPIC_MODEL": "m"},
     "Anthropic", None, None, "key_bad_format"),
    ({"HC_TEST_GROQ_API_KEY": SKA, "HC_TEST_GROQ_MODEL": "m"}, "Groq", None, None, "key_bad_format"),
    ({"HC_TEST_AI_PROVIDER": "anthropic", "HC_TEST_ANTHROPIC_API_KEY": SKA}, "Anthropic", None, None, "model_missing"),
    ({"HC_TEST_AI_PROVIDER": "off", "HC_TEST_GROQ_API_KEY": GSK, "HC_TEST_GROQ_MODEL": "m"}, None, None, None,
     "provider_off"),
    ({"HC_TEST_AI_PROVIDER": "openai"}, None, None, None, "provider_unknown"),
    ({"HC_TEST_AI_API_KEY": SKA, "HC_TEST_AI_MODEL": "x"}, "Groq", None, None, "key_missing"),  # الاسم القديم لا يُقرأ
])
def test_P1_provider_selection_and_separate_keys(extra, provider, key, model, reason):
    cfg = load_config(BASE | extra)                                   # لا ConfigError في أي حالة
    assert (cfg.ai_provider, cfg.ai_api_key, cfg.ai_model, cfg.ai_disabled_reason) == (provider, key, model, reason)
    assert "sk-ant-" not in repr(cfg) and "gsk_" not in repr(cfg)
    client = AX.make_client(cfg)
    if reason is None:
        assert isinstance(client, AX.CLIENTS[provider]) and client.model == model   # لا اتصال عند الإنشاء
    else:
        assert client is None
        assert "غير مفعّل" in AX.disabled_message(cfg)


def test_P1b_disabled_message_in_both_languages_names_provider():
    cfg = load_config(BASE | {"HC_TEST_AI_PROVIDER": "anthropic"})
    assert "Anthropic" in AX.disabled_message(cfg)
    set_lang("en")
    msg = AX.disabled_message(cfg)
    assert msg.startswith("AI explanation is not enabled") and "No Anthropic key" in msg
    assert not re.search(r"[؀-ۿ]", msg)
    lab = AX.ai_label("m", "Anthropic")
    assert lab.startswith("AI-generated explanation (provider: Anthropic, model: m)") and "not medical advice" in lab
    off = load_config(BASE | {"HC_TEST_AI_PROVIDER": "off"})
    assert "turned off" in AX.disabled_message(off)


# ---------------------------------------------------------------- Anthropic عبر المكتبة الرسمية (بلا شبكة)

def test_P2_anthropic_request_shape_pinned_url_key_only_in_header(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    seen = []
    c = AM.real_client(AM.router(seen=seen, messages=lambda r: AM.httpx.Response(
        200, json=AM.message_body("<think>x</think>نص الرد"))))
    assert c.complete("تعليمات", "حقول") == "نص الرد"
    assert [(x["method"], x["url"]) for x in seen] == [("POST", "https://api.anthropic.com/v1/messages")]
    body = seen[0]["body"]
    assert set(body) == {"model", "max_tokens", "system", "messages"}           # لا temperature ولا حقول Groq
    assert body["system"] == "تعليمات" and body["messages"] == [{"role": "user", "content": "حقول"}]
    assert AM.TEST_KEY not in json.dumps(body)
    assert [k for k, v in seen[0]["headers"].items() if AM.TEST_KEY in v]        # المفتاح في ترويسة المصادقة فقط
    assert all(AM.TEST_KEY not in v for k, v in seen[0]["headers"].items() if k not in ("authorization", "x-api-key"))
    real = AX.AnthropicClient(AM.TEST_KEY, AM.MODEL)
    assert str(real._client.base_url).rstrip("/") == "https://api.anthropic.com" and real.provider == "Anthropic"


def _raise(exc):
    def h(req):
        raise getattr(AM.httpx, exc)("simulated", request=req)
    return h


ANTHROPIC_CASES = {
    "429": (AM.err(429, "rate_limit_error"), "provider_rate_limited"),
    "404_model": (AM.err(404, "not_found_error"), "model_unavailable"),
    "400_no_credit": (AM.err(400, "invalid_request_error"), "service_error"),
    "401": (AM.err(401, "authentication_error"), "service_error"),
    "529_overloaded": (AM.err(529, "overloaded_error"), "service_error"),
    "timeout": (_raise("ReadTimeout"), "service_error"),
    "connect": (_raise("ConnectError"), "service_error"),
}


@pytest.mark.parametrize("case", list(ANTHROPIC_CASES))
def test_P3_anthropic_failures_fall_back_and_never_bypass_block(demo, monkeypatch, case):
    AX.clear_cache()
    handler, expected = ANTHROPIC_CASES[case]
    seen = []
    client = AM.real_client(AM.router(messages=handler, seen=seen))
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    before = _counts(demo)
    t0 = time.time()
    res = AX.explain(demo.app, v.nu, type("C", (), {"ai_api_key": AM.TEST_KEY, "ai_model": AM.MODEL,
                                                   "ai_provider": "Anthropic"})(), crit["id"], view_rx_id=v.rx_old["id"])
    assert time.time() - t0 < 10 and len(seen) == 1                          # محاولة واحدة بلا إعادة
    assert res.source == "rule_text" and res.reason == expected and crit["code"] in res.text
    assert _counts(demo) == before                                           # لا تغيير في أي جدول سريري
    with pytest.raises(AD.Blocked):
        v.give()                                                             # منع «أُعطيت» باقٍ
    row = demo.audit_rows(action="ai.explain_result")[-1]
    assert f'"reason":"{expected}"' in row["details"] and '"provider":"Anthropic"' in row["details"]
    if case == "404_model":                                                  # توقف 10 دقائق: لا طلب ولا حجز
        n = len(demo.audit_rows(action="ai.explain"))
        r2 = AX.explain(demo.app, v.ph, type("C", (), {"ai_api_key": AM.TEST_KEY, "ai_model": AM.MODEL,
                                                      "ai_provider": "Anthropic"})(), crit["id"])
        assert r2.reason == "model_unavailable" and len(seen) == 1 and len(demo.audit_rows(action="ai.explain")) == n
    assert verify_chain(demo.admin.engine, demo.admin.hmac_key).ok


def test_P4_anthropic_key_never_in_logs_audit_or_objects(demo, monkeypatch, caplog):
    sentinel = "sk-ant-SENTINEL" + secrets.token_hex(16)
    client = AM.real_client(AM.router(messages=AM.err(401, "authentication_error")), key=sentinel)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    cfg = type("C", (), {"ai_api_key": sentinel, "ai_model": AM.MODEL, "ai_provider": "Anthropic"})()
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    with caplog.at_level(logging.DEBUG):
        for name in ("anthropic", "httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.DEBUG)
        res = AX.explain(demo.app, v.ph, cfg, crit["id"])
    assert res.reason == "service_error" and sentinel not in caplog.text
    with demo.admin.engine.connect() as c:
        dump = json.dumps([list(r) for r in c.execute(text("SELECT * FROM audit_log"))], ensure_ascii=False, default=str)
    assert sentinel not in dump and sentinel not in repr(res)
    conf = load_config(BASE | {"HC_TEST_AI_PROVIDER": "anthropic", "HC_TEST_ANTHROPIC_API_KEY": sentinel,
                               "HC_TEST_ANTHROPIC_MODEL": AM.MODEL})
    assert sentinel not in repr(conf) and sentinel not in str(conf)


# ---------------------------------------------------------------- الشرح بالإنجليزية

def _english_reply(req):
    code = json.loads(json.loads(req.content)["messages"][1]["content"].split("\n", 1)[1])["rule"]["code"]
    return GM.httpx.Response(200, json=GM.chat_body(
        f"Why this alert appeared:\nRule {code} triggered this alert according to the fields.\n"
        "What the system blocks now:\nThe system follows the rule policy.\n"
        "Next workflow step:\nThe clinical pharmacist decides in the system."))


def test_P5_english_payload_has_no_patient_data_or_names_and_passes(seven, monkeypatch):
    """القواعد السبع × الأدوار الثلاثة بالإنجليزية عبر مكتبة groq الحقيقية بناقل وهمي."""
    db = seven["db"]
    monkeypatch.setattr(AX, "PER_SCOPE_PER_HOUR", 1000)
    monkeypatch.setattr(AX, "GLOBAL_PER_HOUR", 1000)
    seen = []
    client = GM.real_client(GM.router(seen=seen, chat=_english_reply))
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    cfg = type("C", (), {"ai_api_key": GM.TEST_KEY, "ai_model": GM.MODEL, "ai_provider": "Groq"})()
    with db.admin.engine.connect() as c:
        catalog = AX._catalog_names(c)
        mrns = {r[0] for r in c.execute(text("SELECT mrn FROM patients"))}
        pnames = {r[0] for r in c.execute(text("SELECT full_name FROM patients"))}
    before = _counts(db)
    for code, a in seven["alerts"].items():
        for role in ("doctor", "pharmacist", "nurse"):
            AX.clear_cache()
            res = AX.explain(db.app, seven["roles"][role], cfg, a["id"], lang="en")
            assert res.source == "ai", (code, role, res.reason)
            p = res.payload
            assert set(p) == {"role", "rule", "alert_state", "alert_position", "alert_cause", "workflow_facts"}
            assert p["rule"]["code"] == code
    posts = [x for x in seen if x["method"] == "POST"]
    assert len(posts) == 21
    for x in posts:
        blob = json.dumps(x["body"], ensure_ascii=False)
        system, user = x["body"]["messages"][0]["content"], x["body"]["messages"][1]["content"]
        assert system.startswith("You are an explanation assistant") and user.startswith("Alert fields (JSON):")
        assert not re.search(r"[؀-ۿ]", user)                      # المدخلات الإنجليزية كلها بالإنجليزية
        for n in catalog | mrns | pnames:                                    # لا أسماء ولا بيانات مرضى
            assert n not in blob
        assert not re.search(r"\bHC-\d+", blob)
    assert _counts(db) == before                                             # لا تغيير في الحالة السريرية


@pytest.mark.parametrize("reply,reason", [
    ("لماذا ظهر التنبيه:\nأطلقت القاعدة {code} التنبيه.\nماذا يمنع النظام الآن:\nالسياسة.\n"
     "الخطوة التالية في سير العمل:\nيقرر الصيدلي.", "not_english"),
    ("Why this alert appeared:\nRule {code} fired.\nWhat the system blocks now:\nThe policy.\n"
     "Next workflow step:\nI recommend an alternative medication.", "forbidden_content"),
    ("Why this alert appeared:\nRule {code} fired.\nWhat the system blocks now:\nThe policy.\n"
     "Next workflow step:\nGive 500 mg instead.", "forbidden_content"),
    ("Why this alert appeared:\nRule {code} fired.\nNext step: the pharmacist decides.", "format"),
    ("Why this alert appeared:\nA rule fired.\nWhat the system blocks now:\nThe policy.\n"
     "Next workflow step:\nThe pharmacist decides.", "rule_code_missing"),
])
def test_P6_english_validator_rejects_and_falls_back_to_english_rule_text(seven, monkeypatch, reply, reason):
    db = seven["db"]
    a = seven["alerts"]["D-R1"]
    client = GM.real_client(GM.router(chat=lambda r: GM.httpx.Response(
        200, json=GM.chat_body(reply.replace("{code}", "D-R1")))))
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    cfg = type("C", (), {"ai_api_key": GM.TEST_KEY, "ai_model": GM.MODEL, "ai_provider": "Groq"})()
    res = AX.explain(db.app, seven["roles"]["pharmacist"], cfg, a["id"], lang="en")
    assert res.source == "rule_text" and res.reason == reason
    assert res.text.startswith("Rule text D-R1: Illustrative alert (D-R1)")
    assert "Resolution policy:" in res.text and not re.search(r"[؀-ۿ]", res.text)


def test_P7_arabic_and_english_explanations_are_cached_separately(seven, monkeypatch):
    db = seven["db"]
    a = seven["alerts"]["D-R2"]
    seen = []

    def chat(req):
        body = json.loads(req.content)
        if body["messages"][0]["content"].startswith("You are"):
            return _english_reply(req)
        return GM.httpx.Response(200, json=GM.chat_body(
            "لماذا ظهر التنبيه:\nأطلقت القاعدة D-R2 التنبيه.\nماذا يمنع النظام الآن:\nسياسة القاعدة.\n"
            "الخطوة التالية في سير العمل:\nيقرر الصيدلي السريري."))
    client = GM.real_client(GM.router(seen=seen, chat=chat))
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    cfg = type("C", (), {"ai_api_key": GM.TEST_KEY, "ai_model": GM.MODEL, "ai_provider": "Groq"})()
    ar = AX.explain(db.app, seven["roles"]["pharmacist"], cfg, a["id"], lang="ar")
    en = AX.explain(db.app, seven["roles"]["pharmacist"], cfg, a["id"], lang="en")
    en2 = AX.explain(db.app, seven["roles"]["pharmacist"], cfg, a["id"], lang="en")
    assert ar.text.startswith("لماذا ظهر التنبيه") and en.text.startswith("Why this alert appeared")
    assert en2.cached and len([x for x in seen if x["method"] == "POST"]) == 2
    row = db.audit_rows(action="ai.explain_result")[-1]
    assert '"lang":"en"' in row["details"]
