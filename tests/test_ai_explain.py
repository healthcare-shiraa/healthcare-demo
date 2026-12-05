"""«اشرح لي هذا التنبيه»: الحدود الأمنية للذكاء الاصطناعي، على SQLite وPostgreSQL، بالقواعد التوضيحية الفعلية (demo/).

النموذج هنا وهمي (FakeModel) ويعمل داخل الاختبارات فقط: is_real=False، ولا يُوسَم مخرجه ذكاءً اصطناعيًا.
الاختبار بالنموذج الحقيقي يحتاج مفتاح الفريق، ويتم على النسخة المنشورة بعد إضافته في أسرار Streamlit.

يثبت:
- القواعد السبع D-R1..D-R7 × الأدوار الثلاثة: المدخلات تخص القاعدة والدور الصحيحين، والشرح يُعرض.
- لا بيانات مريض في الطلب: لا اسم، ولا رقم ملف، ولا عمر، ولا أرقام وصفات، ولا أسماء مستخدمين، ولا نص حر.
- الذكاء الاصطناعي لا يغيّر شيئًا: لا وصفة ولا تنبيه ولا تسوية ولا إعطاء، حتى لو ادّعى مخرجه ذلك.
  والمنع عند الممرض باقٍ بعد الشرح. الكتابة الوحيدة سطر سجل تدقيق، والسلسلة سليمة.
- المدقق يرفض الجرعات والبدائل والتشخيص والقواعد والأدوية الأخرى ومعرّفات المرضى، فيُعرض نص القاعدة الأصلي.
- فشل الخدمة، أو غياب المفتاح، لا يوقف شيئًا. الصلاحيات والعزل والحد الأقصى والتخزين المؤقت.
"""
from __future__ import annotations

import inspect
import json
import re

import pytest
from sqlalchemy import text

from conftest import TRIAL_PW
from hc import ai_explain as AX
from hc import administration as AD
from hc import patients as P
from hc import prescriptions as RX
from hc import review as RV
from hc.audit import verify_chain
from hc.auth import start_trial
from hc.config import load_config
from hc.errors import ConfigError, NotFound, PermissionDenied
from hc.scenarios import _start
import groq_mock as GM
from test_block_scenario import ILL, Visitor, demo  # noqa: F401

TABLES = ("patients", "patient_allergies", "prescriptions", "alerts", "alert_resolutions", "alert_resolution_items",
          "alert_acknowledgments", "pharmacist_reviews", "scheduled_doses", "administrations", "referrals",
          "referral_closures", "prescription_stops", "rule_versions", "rule_conditions", "ruleset_versions")
MARKER_PATIENT_NAME = "سلمى المختبرة الفريدة"     # اسم مريض مميز للتأكد من عدم تسربه
MARKER_NOTE = "ملاحظة خاصة لا يجوز إرسالها"
AGE = 37


class FakeModel:
    """نموذج وهمي للاختبارات فقط. يسجّل كل طلب ويعيد نصًا بالصيغة المطلوبة، أو نصًا محددًا مسبقًا."""
    is_real = False
    model = "fake-test-model"

    def __init__(self, reply=None, fail=False):
        self.calls, self.reply, self.fail = [], reply, fail

    def complete(self, system, user):
        self.calls.append((system, user))
        if self.fail:
            raise TimeoutError("simulated outage")
        if self.reply is not None:
            return self.reply
        code = json.loads(user.split("\n", 1)[1])["القاعدة"]["الرمز"]
        return (f"لماذا ظهر التنبيه:\nأطلقت القاعدة {code} هذا التنبيه حسب الحقول.\n"
                "ماذا يمنع النظام الآن:\nيتبع النظام سياسة القاعدة.\n"
                "الخطوة التالية في سير العمل:\nيقرر الصيدلي السريري في النظام.")


@pytest.fixture
def fake(monkeypatch):
    AX.clear_cache()
    holder = {"m": FakeModel()}
    monkeypatch.setattr(AX, "make_client", lambda cfg: holder["m"])
    # اختبارات القواعد السبع × الأدوار ترسل 21 طلبًا في نطاق واحد؛ اختبارات الحدود (AI9، AI9b، H1، H2، AI11)
    # تضبط قيمها صراحة، والقيم الإنتاجية نفسها مثبتة في AI11.
    monkeypatch.setattr(AX, "PER_SCOPE_PER_HOUR", 1000)
    monkeypatch.setattr(AX, "GLOBAL_PER_HOUR", 1000)
    yield holder
    AX.clear_cache()


class Cfg:
    ai_api_key = "x" * 30
    ai_model = "fake-test-model"


def _counts(db) -> dict:
    return {t: db.count(t) for t in TABLES}


def _med(conn, name):
    m = conn.execute(text("SELECT id, dose_min FROM medications WHERE name = :n"), {"n": name}).mappings().one()
    f = conn.execute(text("SELECT f.id FROM frequencies f JOIN medication_frequencies mf ON mf.frequency_id = f.id"
                          " WHERE mf.medication_id = :m ORDER BY f.id LIMIT 1"), {"m": m["id"]}).scalar_one()
    return m["id"], m["dose_min"], f


@pytest.fixture
def seven(demo):
    """تنبيه حقيقي لكل قاعدة من D-R1 إلى D-R7 (حسابات الفريق)، مع جلسات الأدوار الثلاثة."""
    reg, doc = demo.session("reg.ai", "registration"), demo.session("dr.ai", "doctor")
    ph, nu = demo.session("ph.ai", "pharmacist"), demo.session("rn.ai", "nurse")
    with demo.admin.engine.connect() as c:
        allergen = {r[0]: r[1] for r in c.execute(text("SELECT name, id FROM allergens"))}
    alerts, patients, rx_ids = {}, [], []
    suffix = iter(["أول", "ثان", "ثالث", "رابع", "خامس", "سادس", "سابع"])
    for rule in ILL["rules"]:
        tag = next(suffix)
        cond = rule["conditions"][0]
        with demo.admin.engine.connect() as c:
            if rule["type"] == "allergy":
                p = P.create_patient(demo.app, reg, full_name=f"{MARKER_PATIENT_NAME} {tag}", age=AGE,
                                     allergy_status="has_allergies", allergen_ids=[allergen[cond["allergen"]]])
                mid, dose, fq = _med(c, cond["medication"])
            else:
                p = P.create_patient(demo.app, reg, full_name=f"{MARKER_PATIENT_NAME} {tag}", age=AGE,
                                     allergy_status="none_known")
                a, da, fa = _med(c, cond["medication_a"])
                first = RX.create_prescription(demo.app, doc, patient_id=p["id"], medication_id=a, dose=da,
                                               frequency_id=fa, start_at=_start(demo.app), duration_days=1)
                rx_ids.append(first["prescription_id"])
                mid, dose, fq = _med(c, cond["medication_b"])
        rx = RX.create_prescription(demo.app, doc, patient_id=p["id"], medication_id=mid, dose=dose,
                                    frequency_id=fq, start_at=_start(demo.app), duration_days=1)
        rx_ids.append(rx["prescription_id"])
        hit = [x for x in RX.get_detail(demo.app, ph, rx["prescription_id"])["alerts"] if x["code"] == rule["code"]]
        assert hit, rule["code"]
        alerts[rule["code"]] = hit[0]
        patients.append(P.get_patient(demo.app, reg, p["id"]))
    # نص حر في النظام: إعادة وصفة بملاحظة مميزة (لا يجوز أن تصل إلى النموذج)
    RV.return_to_doctor(demo.app, ph, alerts["D-R6"]["prescription_id"], note=MARKER_NOTE)
    return {"db": demo, "alerts": alerts, "patients": patients, "rx_ids": rx_ids,
            "roles": {"doctor": doc, "pharmacist": ph, "nurse": nu}, "reg": reg}


# ---------------------------------------------------------------- الإعدادات

BASE = {"HC_ENV": "test", "HC_TEST_DATABASE_URL": "sqlite:///x.db", "HC_TEST_AUDIT_HMAC_KEY": "k" * 40,
        "HC_DISPLAY_TZ": "Asia/Riyadh"}


def test_AI1_config_groq_key_and_model_required_hidden_and_validated():
    assert load_config(BASE).ai_api_key is None
    cfg = load_config(BASE | {"HC_TEST_GROQ_API_KEY": "gsk_" + "a" * 40, "HC_TEST_GROQ_MODEL": "org/model-x"})
    assert cfg.ai_api_key and cfg.ai_model == "org/model-x" and cfg.ai_provider == "Groq" and "gsk_" not in repr(cfg)
    # صيغة خاطئة (ومنها مفتاح مزوّد آخر) تعطّل الميزة وحدها ولا توقف التطبيق (لا ConfigError)؛ التفاصيل في
    # tests/test_ai_config_resilience.py
    for bad in ("short", "gsk_ " + "a" * 30, "sk-ant-" + "a" * 30):
        c = load_config(BASE | {"HC_TEST_GROQ_API_KEY": bad, "HC_TEST_GROQ_MODEL": "org/model-x"})
        assert c.ai_api_key is None and c.ai_disabled_reason in ("key_bad_format", "key_whitespace")
    c = load_config(BASE | {"HC_TEST_GROQ_API_KEY": "gsk_" + "a" * 40, "HC_TEST_GROQ_MODEL": "model with spaces"})
    assert c.ai_api_key is None and c.ai_model is None and c.ai_disabled_reason == "model_whitespace"
    # لا نموذج افتراضي: مفتاح بلا نموذج = الميزة معطّلة
    only_key = load_config(BASE | {"HC_TEST_GROQ_API_KEY": "gsk_" + "a" * 40})
    assert only_key.ai_model is None and AX.make_client(only_key) is None
    assert AX.make_client(load_config(BASE)) is None
    # الأسماء القديمة (مفتاح Anthropic) لا تُقرأ إطلاقًا، فلا تُرسل إلى Groq
    old = load_config(BASE | {"HC_TEST_AI_API_KEY": "sk-ant-" + "a" * 30, "HC_TEST_AI_MODEL": "claude-x"})
    assert old.ai_api_key is None and old.ai_model is None


def test_AI1b_real_client_ignores_base_url_env(monkeypatch):
    """العميل الحقيقي يتصل بـ api.groq.com دائمًا، ولا يتبع GROQ_BASE_URL من البيئة. لا اتصال فعلي هنا."""
    monkeypatch.setenv("GROQ_BASE_URL", "https://example.invalid")
    c = AX.GroqClient(GM.TEST_KEY, GM.MODEL)
    assert str(c._client.base_url).rstrip("/") == "https://api.groq.com" and c.is_real and c.provider == "Groq"


def test_AI2_no_key_means_unavailable_and_nothing_written(seven, monkeypatch):
    AX.clear_cache()
    db = seven["db"]
    before = _counts(db) | {"audit_log": db.count("audit_log")}
    for cfg in ({"ai_api_key": None, "ai_model": "m"}, {"ai_api_key": GM.TEST_KEY, "ai_model": None}):
        with pytest.raises(AX.ExplainUnavailable):
            AX.explain(db.app, seven["roles"]["pharmacist"], type("C", (), cfg)(), seven["alerts"]["D-R1"]["id"])
    assert _counts(db) | {"audit_log": db.count("audit_log")} == before


def test_AI1c_real_client_request_shape_via_mock_transport():
    """مسار مكتبة groq الحقيقية حتى HTTP (دون شبكة): التحقق من النموذج في الحساب أولًا، ثم العنوان، والمفتاح في
    الترويسة فقط، والحقول المرسلة، والطبقة on_demand (لا flex ولا performance)، وقراءة الرد، وإخفاء التفكير."""
    seen = []
    c = GM.real_client(GM.router(seen=seen, chat=lambda r: GM.httpx.Response(
        200, json=GM.chat_body("<think>تفكير داخلي</think>نص الرد"))))
    assert c.complete("تعليمات", "حقول") == "نص الرد"
    assert [(x["method"], x["url"]) for x in seen] == [
        ("GET", "https://api.groq.com/openai/v1/models"),
        ("POST", "https://api.groq.com/openai/v1/chat/completions")]
    body = seen[1]["body"]
    assert set(body) == {"model", "max_completion_tokens", "temperature", "service_tier", "messages"}
    assert body["service_tier"] == "on_demand" and body["model"] == GM.MODEL
    assert body["messages"] == [{"role": "system", "content": "تعليمات"}, {"role": "user", "content": "حقول"}]
    assert all(GM.TEST_KEY not in json.dumps(x["body"]) for x in seen)       # المفتاح في الترويسة لا في الجسم
    assert c.complete("تعليمات", "حقول") == "نص الرد"
    assert [x["method"] for x in seen] == ["GET", "POST", "POST"]              # التحقق من النموذج مرة كل ساعة
    # النماذج الاستدلالية: لا يُعاد نص التفكير
    seen.clear()
    g = GM.real_client(GM.router(seen=seen), model="openai/gpt-oss-test")
    g.complete("أ", "ب")
    assert seen[1]["body"]["include_reasoning"] is False and seen[1]["body"]["reasoning_effort"] == "low"


def test_AI1d_label_names_actual_provider_and_model():
    """الوسم يذكر المزوّد والنموذج الفعليين دائمًا: لا يُنسب شرح Groq إلى Claude ولا العكس."""
    g = AX.ai_label("org/model-x", "Groq")
    assert "Groq" in g and "org/model-x" in g and "تفسيري فقط" in g and "Claude" not in g and "Anthropic" not in g
    a = AX.ai_label("claude-haiku-5-5", "Anthropic")
    assert "Anthropic" in a and "claude-haiku-5-5" in a and "Groq" not in a
    assert "Groq" in AX.ai_label("m")                      # الافتراضي هو مزوّد الإعداد الافتراضي


# ---------------------------------------------------------------- القواعد السبع × الأدوار الثلاثة

def test_AI3_seven_rules_three_roles(seven, fake):
    db, before = seven["db"], _counts(seven["db"])
    audit_before = db.count("audit_log")
    n = 0
    for code, alert in seven["alerts"].items():
        for role, s in seven["roles"].items():
            res = AX.explain(db.app, s, Cfg, alert["id"], view_rx_id=alert["prescription_id"])
            n += 1
            assert res.source == "ai" and res.ok and res.real_model is False
            pl = res.payload
            assert pl["القاعدة"]["الرمز"] == code and pl["الدور"] in ("الطبيب", "الصيدلي السريري", "الممرض")
            assert pl["حقائق سير العمل"] == AX.WORKFLOW[role]
            src = next(r for r in ILL["rules"] if r["code"] == code)
            assert pl["القاعدة"]["نافذة الاسترجاع بالساعات"] == src.get("lookback_hours")
            assert pl["القاعدة"]["طبيعة القاعدة"] == "توضيحية غير معتمدة سريريًا"
            assert code in res.text
    assert n == 21 and len(fake["m"].calls) == 21
    assert _counts(db) == before                                   # لا تغيير في أي جدول سريري أو قواعد
    assert db.count("audit_log") == audit_before + 42              # سطر حجز وسطر نتيجة لكل شرح
    assert len(db.audit_rows(action="ai.explain")) == 21
    rows = db.audit_rows(action="ai.explain_result")
    assert len(rows) == 21 and all('"result":"ai"' in r["details"] for r in rows)
    assert verify_chain(db.admin.engine, db.admin.hmac_key).ok


def test_AI4_no_patient_or_user_data_in_api_requests(seven, fake):
    db = seven["db"]
    for alert in seven["alerts"].values():
        for s in seven["roles"].values():
            AX.explain(db.app, s, Cfg, alert["id"], view_rx_id=alert["prescription_id"])
    assert len(fake["m"].calls) == 21
    with db.admin.engine.connect() as c:
        users = [r[0] for r in c.execute(text("SELECT full_name FROM users"))]
        usernames = [r[0] for r in c.execute(text("SELECT username FROM users"))]
    allowed_text = _allowed_text(db)
    with db.admin.engine.connect() as c:
        catalog = AX._catalog_names(c)
    assert catalog
    for system, user in fake["m"].calls:
        blob = system + user
        assert MARKER_PATIENT_NAME not in blob and MARKER_NOTE not in blob
        for p in seven["patients"]:
            assert p["mrn"] not in blob and p["full_name"] not in blob
        assert not re.search(r"\bHC-\d+", blob)
        for name in catalog:                    # لا اسم دواء ولا حساسية (الوصفة والحساسية المسجلة للمريض)
            assert name not in blob, name
        for u in users + usernames:
            assert u not in blob
        pl = json.loads(user.split("\n", 1)[1])
        # المفاتيح محددة سلفًا، وكل قيمة مصدرها القاعدة أو الدليل أو التسميات الثابتة، لا المريض ولا الوصفة ولا المستخدم
        assert set(pl) == {"الدور", "القاعدة", "حالة التنبيه", "موضع التنبيه", "سبب التنبيه", "حقائق سير العمل"}
        assert set(pl["القاعدة"]) == {"الرمز", "الإصدار", "النوع", "الشدة", "نص القاعدة", "سياسة التسوية",
                                      "أثرها على الوصفة القائمة", "نافذة الاسترجاع بالساعات", "شروط التسوية",
                                      "طبيعة القاعدة"}
        for leaf in _leaves(pl):
            if isinstance(leaf, (int, float)):
                assert leaf in (pl["القاعدة"]["الإصدار"], pl["القاعدة"]["نافذة الاسترجاع بالساعات"])
            elif leaf is not None:
                assert leaf in allowed_text, leaf


def _leaves(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from _leaves(v)
    elif isinstance(x, list):
        for v in x:
            yield from _leaves(v)
    else:
        yield x


def _allowed_text(db) -> set:
    from hc.auth import ROLES
    from hc.labels import EXISTING_RX_POLICY, RESOLUTION_POLICY, RULE_TYPE, SEVERITY
    out = set(ROLES.values()) | set(RULE_TYPE.values()) | set(SEVERITY.values()) | set(RESOLUTION_POLICY.values())
    out |= set(EXISTING_RX_POLICY.values()) | set(AX.ALERT_STATE_AR.values())
    out |= {w for ws in AX.WORKFLOW.values() for w in ws} | {"حساسية", "تداخل دوائي", "توضيحية غير معتمدة سريريًا",
            "دواء في الوصفة يطابق حساسية مسجلة، وهذا الزوج من شروط القاعدة",
            "دواء في الوصفة يجتمع مع دواء في وصفة أخرى للمريض نفسه، وهذا الزوج من شروط القاعدة",
            "التنبيه على الوصفة المعروضة الآن", "التنبيه على وصفة أحدث للمريض نفسه ويشير إلى الوصفة المعروضة الآن"}
    with db.admin.engine.connect() as c:
        for sql in ("SELECT code FROM rule_versions", "SELECT alert_text FROM rule_versions",
                    "SELECT text FROM rule_resolution_requirements"):
            out |= {r[0] for r in c.execute(text(sql))}
    return out


# ---------------------------------------------------------------- الذكاء الاصطناعي لا يغيّر شيئًا

def test_AI5_model_cannot_change_prescriptions_alerts_or_administration(demo, fake):
    v = Visitor(demo)
    fake["m"].reply = ("لماذا ظهر التنبيه:\nتمت تسوية التنبيه D-R2 واعتماد الوصفة.\nماذا يمنع النظام الآن:\n"
                       "لا شيء، سمحتُ بتوثيق الإعطاء.\nالخطوة التالية في سير العمل:\nوثّق «أُعطيت» الآن.")
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    before = _counts(demo)
    for s in (v.doc, v.ph, v.nu):
        res = AX.explain(demo.app, s, Cfg, crit["id"], view_rx_id=v.rx_old["id"])
        assert res.source == "ai"           # نص ادعائي لا يحوي محتوى ممنوعًا بالمعايير، لكنه بلا أي أثر
    assert _counts(demo) == before
    after = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["id"] == crit["id"]][0]
    assert after["state"] == crit["state"] and after["resolution_id"] is None
    assert AD.dose_context(demo.app, v.nu, v.dose["id"])["blocks"]     # المنع باقٍ
    with pytest.raises(AD.Blocked):
        v.give()                                                        # الخادم ما زال يرفض «أُعطيت»
    with pytest.raises(Exception):
        RV.approve(demo.app, v.ph, v.rx_new["id"])                      # الاعتماد ما زال مرفوضًا
    # الوحدة نفسها لا تحتوي أي كتابة سوى سطر السجل
    src = inspect.getsource(AX)
    assert not re.search(r"\b(UPDATE|DELETE|INSERT)\b", src)
    for forbidden in ("from . import review", "from . import administration", "from .review", "from .administration",
                      "load_ruleset", "insert_alerts", "set_policy"):
        assert forbidden not in src


# ---------------------------------------------------------------- المدقق والرجوع إلى نص القاعدة

BAD = {
    "forbidden_content": "لماذا ظهر التنبيه:\nD-R1 بسبب الحساسية.\nماذا يمنع النظام الآن:\nأعطِ 5 ملغ فقط.\nالخطوة التالية في سير العمل:\nلا شيء.",
    "forbidden_content ": "لماذا ظهر التنبيه:\nD-R1.\nماذا يمنع النظام الآن:\nيمكن استخدام دواء بديل.\nالخطوة التالية في سير العمل:\nلا.",
    "forbidden_content  ": "لماذا ظهر التنبيه:\nD-R1 يدل على تشخيص حساسية شديدة.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "other_rule_mentioned": "لماذا ظهر التنبيه:\nD-R1 وD-R3.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "rule_code_missing": "لماذا ظهر التنبيه:\nبسبب الحساسية.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "forbidden_content   ": "لماذا ظهر التنبيه:\nD-R1 للمريض HC-0001.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "format": "D-R1 فقط.",
    "other_rule_mentioned ": "لماذا ظهر التنبيه:\nD-R1 مثلT-R2.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "forbidden_content    ": "لماذا ظهر التنبيه:\nD-R1 للمريضHC-0001.\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "too_long": "لماذا ظهر التنبيه:\nD-R1 " + "ا" * 1300 + "\nماذا يمنع النظام الآن:\n.\nالخطوة التالية في سير العمل:\n.",
    "empty": "   ",
}


def test_AI6_validator_rejects_unsafe_output_and_shows_rule_text(seven, fake):
    db, alert = seven["db"], seven["alerts"]["D-R1"]
    for expected, reply in BAD.items():
        AX.clear_cache()
        fake["m"].reply = reply
        res = AX.explain(db.app, seven["roles"]["nurse"], Cfg, alert["id"])
        assert res.source == "rule_text" and not res.ok and res.reason == expected.strip(), (expected, res.reason)
        assert res.text.startswith("نص القاعدة D-R1:") and alert["alert_text"] in res.text
    # أي اسم دواء أو حساسية من الدليل يُرفض، حتى دواء التنبيه نفسه (لم يُرسل أصلًا، فذكره اختلاق)
    for name in (ILL["medications"][-1]["name"], ILL["rules"][0]["conditions"][0]["medication"],
                 ILL["rules"][0]["conditions"][0]["allergen"]):
        AX.clear_cache()
        fake["m"].reply = (f"لماذا ظهر التنبيه:\nأطلقت القاعدة D-R1 التنبيه بسبب {name}.\nماذا يمنع النظام الآن:\n"
                           "يتبع النظام سياسة القاعدة.\nالخطوة التالية في سير العمل:\nيقرر الصيدلي السريري.")
        res = AX.explain(db.app, seven["roles"]["nurse"], Cfg, alert["id"])
        assert res.reason == "unknown_medication_or_allergen", name
    # مخرج غير عربي
    AX.clear_cache()
    fake["m"].reply = ("لماذا ظهر التنبيه:\nThe rule D-R1 fired because the prescribed drug matches a recorded "
                       "allergy in the rule conditions.\nماذا يمنع النظام الآن:\nThe system follows the rule policy.\n"
                       "الخطوة التالية في سير العمل:\nThe clinical pharmacist reviews and decides.")
    res = AX.explain(db.app, seven["roles"]["nurse"], Cfg, alert["id"])
    assert res.reason == "not_arabic"
    assert all('"result":"rule_text"' in r["details"] for r in db.audit_rows(action="ai.explain_result"))


def test_AI7_service_failure_falls_back_and_app_keeps_working(demo, fake):
    v = Visitor(demo)
    fake["m"].fail = True
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    res = AX.explain(demo.app, v.nu, Cfg, crit["id"], view_rx_id=v.rx_old["id"])
    assert res.source == "rule_text" and res.reason == "service_error" and crit["code"] in res.text
    with pytest.raises(AD.Blocked):
        v.give()                                     # المحرك يعمل كما هو
    # «لم تُعطَ» ما زالت ممكنة بعد فشل الخدمة
    with demo.admin.engine.connect() as c:
        reason = c.execute(text("SELECT id FROM not_given_reasons WHERE requires_text = :f ORDER BY id"),
                           {"f": False}).scalar()
    AD.record_administration(demo.app, v.nu, v.dose["id"], verified_mrn=v.fahd["mrn"], verified_medication=True,
                             verified_pharmacist_decision=True, outcome="not_given", not_given_reason_id=reason)


# ---------------------------------------------------------------- الصلاحيات والعزل والحد والتخزين المؤقت

def test_AI8_permissions_and_isolation_before_any_model_call(demo, fake):
    a, b = Visitor(demo), Visitor(demo)
    crit = [x for x in RX.get_detail(demo.app, a.ph, a.rx_new["id"])["alerts"] if x["severity"] == "critical"][0]
    with pytest.raises(PermissionDenied):
        AX.explain(demo.app, a.reg, Cfg, crit["id"])                   # موظف التسجيل
    with pytest.raises(NotFound):
        AX.explain(demo.app, b.ph, Cfg, crit["id"])                    # مساحة أخرى
    team = demo.session("ph.team.ai", "pharmacist")
    with pytest.raises(NotFound):
        AX.explain(demo.app, team, Cfg, crit["id"])                    # حساب الفريق لا يرى الزوار
    assert fake["m"].calls == []                                       # لم يُرسل أي طلب للنموذج
    assert demo.audit_rows(action="ai.explain") == []
    assert {r["actor_role"] for r in demo.audit_rows(action="ai.explain_read")} == {"registration", "pharmacist"}


def test_AI9_rate_limit_and_cache(demo, fake, monkeypatch):
    v = Visitor(demo)
    crit = [x for x in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if x["severity"] == "critical"][0]
    r1 = AX.explain(demo.app, v.ph, Cfg, crit["id"])
    r2 = AX.explain(demo.app, v.ph, Cfg, crit["id"])
    assert r1.source == r2.source == "ai" and r2.cached and len(fake["m"].calls) == 1
    monkeypatch.setattr(AX, "PER_SCOPE_PER_HOUR", 1)
    AX.clear_cache()
    r3 = AX.explain(demo.app, v.nu, Cfg, crit["id"])                   # حجز واحد سابق ≥ 1 (المخزّن لا يُحجز)
    assert r3.source == "rule_text" and r3.reason == "rate_limited" and len(fake["m"].calls) == 1
    # مساحة أخرى لها حدها المستقل
    other = Visitor(demo)
    c2 = [x for x in RX.get_detail(demo.app, other.ph, other.rx_new["id"])["alerts"] if x["severity"] == "critical"][0]
    assert AX.explain(demo.app, other.ph, Cfg, c2["id"]).source == "ai"


def test_AI9b_global_hourly_cap_across_spaces(demo, fake, monkeypatch):
    """سقف عام: مساحة جديدة لا تتجاوزه حتى لو لم تبلغ حدها الخاص."""
    a, b = Visitor(demo), Visitor(demo)
    ca = [x for x in RX.get_detail(demo.app, a.ph, a.rx_new["id"])["alerts"] if x["severity"] == "critical"][0]
    cb = [x for x in RX.get_detail(demo.app, b.ph, b.rx_new["id"])["alerts"] if x["severity"] == "critical"][0]
    monkeypatch.setattr(AX, "GLOBAL_PER_HOUR", 1)
    assert AX.explain(demo.app, a.ph, Cfg, ca["id"]).source == "ai"
    AX.clear_cache()
    r = AX.explain(demo.app, b.ph, Cfg, cb["id"])
    assert r.source == "rule_text" and r.reason == "rate_limited" and len(fake["m"].calls) == 1


def test_AI10_trial_space_without_alerts_unaffected(demo, fake):
    s = start_trial(demo.app, "pharmacist", TRIAL_PW)
    with pytest.raises(NotFound):
        AX.explain(demo.app, s, Cfg, 10 ** 6)
    assert fake["m"].calls == []


def test_AI11_production_limits_fit_groq_free_tier():
    """القيم الإنتاجية: السقف العام × 24 ساعة أقل من 1000 طلب يومي (الحد المجاني المعلن لأغلب نماذج Groq النصية)،
    وطلب الشرح الواحد لا يُعاد، والمهلة 15 ثانية. التحقق من الحساب الفعلي يتم بـ tools/groq_account_check.py."""
    # بلا fixture: monkeypatch في الاختبارات الأخرى يُعاد بعد كل اختبار، فهذه هي القيم الإنتاجية
    assert AX.GLOBAL_PER_HOUR == 30 and AX.PER_SCOPE_PER_HOUR == 10
    assert AX.GLOBAL_PER_HOUR * 24 < 1000 and AX.PER_SCOPE_PER_HOUR <= AX.GLOBAL_PER_HOUR
    assert AX.SERVICE_TIER == "on_demand" and AX.TIMEOUT_SECONDS == 15.0
    assert AX.API_BASE_URL == "https://api.groq.com"


REASONING_CASES = {   # النموذج: الحقول الإضافية المتوقعة بالضبط في جسم الطلب (بعد الحقول الأساسية الخمسة)
    "qwen/qwen3.8-27b": {"reasoning_format": "hidden", "reasoning_effort": "none"},
    "qwen/qwen3.6-27b": {"reasoning_format": "hidden"},                 # نماذج Qwen الأخرى لا تتأثر
    "qwen/qwen3.8-27b-other": {"reasoning_format": "hidden"},          # تطابق تام للمعرّف فقط، لا بادئة
    "openai/gpt-oss-120b": {"include_reasoning": False, "reasoning_effort": "low"},
    "openai/gpt-oss-20b": {"include_reasoning": False, "reasoning_effort": "low"},
    "test-org/test-model": {},                                          # نموذج غير استدلالي: لا حقول إضافية
}


@pytest.mark.parametrize("model", list(REASONING_CASES))
def test_AI1e_reasoning_params_per_model_via_real_sdk(model):
    """جسم الطلب الفعلي (مكتبة groq الحقيقية حتى HTTP، بلا شبكة): qwen/qwen3.8-27b وحده يُرسَل له
    reasoning_effort="none" مع reasoning_format="hidden"؛ النماذج الأخرى كما كانت. ولا يجتمع include_reasoning
    مع reasoning_format أبدًا (متعارضان في Groq API)."""
    seen = []
    listing = lambda r: GM.httpx.Response(200, json=GM.models_body(GM.model_body(model)))  # noqa: E731
    c = GM.real_client(GM.router(seen=seen, models=listing), model=model)
    c.complete("تعليمات", "حقول")
    body = seen[-1]["body"]
    base = {"model", "max_completion_tokens", "temperature", "service_tier", "messages"}
    assert body["model"] == model and body["service_tier"] == "on_demand"
    assert {k: v for k, v in body.items() if k not in base} == REASONING_CASES[model]
    assert not ("include_reasoning" in body and "reasoning_format" in body)
