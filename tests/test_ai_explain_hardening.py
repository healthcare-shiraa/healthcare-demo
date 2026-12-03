"""تقوية ميزة «اشرح لي هذا التنبيه»: حدود التكلفة تحت التزامن، والأعطال الحقيقية لمكتبة Anthropic، وحماية المفتاح،
وحالة D-R6 مع الممرض. على SQLite وPostgreSQL. لا اتصال بالشبكة: مكتبة Anthropic الحقيقية مع ناقل HTTP وهمي.

حدود هذا الاختبار: التزامن هنا خيوط في عملية واحدة على قاعدة محلية. لم تُحاكَ استضافة Streamlit ولا زمن الاستجابة
في Neon ولا مستخدمون حقيقيون متزامنون. الحجز ذري بقفل في قاعدة البيانات نفسها، فيسري على أكثر من عملية.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time

import pytest
from sqlalchemy import text

from conftest import TRIAL_PW
from hc import ai_explain as AX
from hc import administration as AD
from hc import patients as P
from hc import prescriptions as RX
from hc import review as RV
from hc.audit import verify_chain
from hc.auth import trial_login
from hc.scenarios import _start
from test_ai_explain import Cfg
from test_block_scenario import Visitor, demo  # noqa: F401


class SlowFake:
    is_real = False
    model = "fake-test-model"

    def __init__(self, delay=0.25):
        self.calls, self.delay, self.lock = 0, delay, threading.Lock()

    def complete(self, system, user):
        with self.lock:
            self.calls += 1
        time.sleep(self.delay)
        code = json.loads(user.split("\n", 1)[1])["القاعدة"]["الرمز"]
        return (f"لماذا ظهر التنبيه:\nأطلقت القاعدة {code} التنبيه.\nماذا يمنع النظام الآن:\nحسب سياسة القاعدة.\n"
                "الخطوة التالية في سير العمل:\nيقرر الصيدلي السريري.")


def _alerts(db, v):
    out = []
    for rx in (v.rx_new["id"],):
        out += [a["id"] for a in RX.get_detail(db.app, v.ph, rx)["alerts"]]
    laila = [r for r in RX.list_prescriptions(db.app, v.ph) if r["status"] == "awaiting_pharmacist"
             and r["id"] != v.rx_new["id"]]
    for r in laila:
        out += [a["id"] for a in RX.get_detail(db.app, v.ph, r["id"])["alerts"]]
    return out


def _run_parallel(jobs):
    results, errors = [None] * len(jobs), []
    barrier = threading.Barrier(len(jobs))

    def work(i, fn):
        try:
            barrier.wait()
            results[i] = fn()
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=work, args=(i, f)) for i, f in enumerate(jobs)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    return results, errors


# ---------------------------------------------------------------- الحدود تحت التزامن

def test_H1_global_cap_holds_under_concurrency_across_new_spaces(demo, monkeypatch):
    AX.clear_cache()
    fake = SlowFake()
    monkeypatch.setattr(AX, "make_client", lambda cfg: fake)
    monkeypatch.setattr(AX, "GLOBAL_PER_HOUR", 3)
    spaces = [Visitor(demo) for _ in range(4)]                          # أربع مساحات جديدة
    jobs = []
    for v in spaces:
        for aid in _alerts(demo, v):
            jobs.append(lambda v=v, aid=aid: AX.explain(demo.app, v.ph, Cfg, aid))
    assert len(jobs) >= 8
    results, errors = _run_parallel(jobs)
    assert not errors, errors
    ai = [r for r in results if r.source == "ai"]
    assert fake.calls == len(ai) == len(demo.audit_rows(action="ai.explain")) <= 3
    assert {r.reason for r in results if r.source != "ai"} <= {"rate_limited", "busy"}
    print("H1 parallel:", len(jobs), "طلبًا متزامنًا؛ للنموذج:", fake.calls, "؛ أسباب الرفض:",
          sorted({r.reason for r in results if r.source != "ai"}))
    # استكمال حتى السقف تسلسليًا (إن انشغل القفل في الدفعة المتزامنة)، ثم لا يُسمح بأي طلب إضافي
    for v in spaces:
        for aid in _alerts(demo, v):
            AX.clear_cache()
            AX.explain(demo.app, v.nu, Cfg, aid)
    assert fake.calls == 3 == len(demo.audit_rows(action="ai.explain"))
    # مساحة جديدة بعد بلوغ السقف لا تتجاوزه
    v = Visitor(demo)
    r = AX.explain(demo.app, v.ph, Cfg, _alerts(demo, v)[0])
    assert r.source == "rule_text" and r.reason == "rate_limited" and fake.calls == 3
    assert verify_chain(demo.admin.engine, demo.admin.hmac_key).ok


def test_H2_per_space_cap_holds_with_many_sessions_in_one_space(demo, monkeypatch):
    AX.clear_cache()
    fake = SlowFake()
    monkeypatch.setattr(AX, "make_client", lambda cfg: fake)
    monkeypatch.setattr(AX, "PER_SCOPE_PER_HOUR", 2)
    v = Visitor(demo)
    sp = (v.reg.space_id, v.reg.space_token)
    sessions = [v.doc, v.ph, v.nu] + [trial_login(demo.app, r, TRIAL_PW, space=sp) for r in ("pharmacist", "nurse", "doctor")]
    aids = _alerts(demo, v)
    jobs = [lambda s=s, i=i: AX.explain(demo.app, s, Cfg, aids[i % len(aids)]) for i, s in enumerate(sessions)]
    AX.clear_cache()
    results, errors = _run_parallel(jobs)
    assert not errors, errors
    assert fake.calls == len(demo.audit_rows(action="ai.explain")) <= 2
    # مساحة أخرى لها حدها الخاص
    w = Visitor(demo)
    assert AX.explain(demo.app, w.ph, Cfg, _alerts(demo, w)[0]).source == "ai"


# ---------------------------------------------------------------- أعطال حقيقية من مكتبة Anthropic (بلا شبكة)

def _real_client_with(handler, key):
    import anthropic
    import httpx2
    c = AX.AnthropicClient(key, "claude-haiku-5-5")
    c._client = anthropic.Anthropic(api_key=key, base_url=AX.API_BASE_URL, max_retries=0, timeout=2.0,
                                    http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    return c


def _err(status, typ):
    import httpx2
    return lambda req: httpx2.Response(status, json={"type": "error", "error": {"type": typ, "message": "x"}})


def _raise(exc_name):
    import httpx2

    def h(req):
        raise getattr(httpx2, exc_name)("simulated", request=req)
    return h


@pytest.mark.parametrize("case", ["timeout", "connect", "429", "500", "529", "401"])
def test_H3_api_failures_fall_back_and_never_bypass_block(demo, monkeypatch, case):
    AX.clear_cache()
    handler = {"timeout": _raise("ReadTimeout"), "connect": _raise("ConnectError"),
               "429": _err(429, "rate_limit_error"), "500": _err(500, "api_error"),
               "529": _err(529, "overloaded_error"), "401": _err(401, "authentication_error")}[case]
    client = _real_client_with(handler, "sk-ant-" + "q" * 30)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    t0 = time.time()
    res = AX.explain(demo.app, v.nu, Cfg, crit["id"], view_rx_id=v.rx_old["id"])
    assert time.time() - t0 < 10
    assert res.source == "rule_text" and res.reason == "service_error" and crit["code"] in res.text
    with pytest.raises(AD.Blocked):
        v.give()                                                       # المنع باقٍ بعد الفشل
    with demo.admin.engine.connect() as c:
        reason = c.execute(text("SELECT id FROM not_given_reasons WHERE requires_text = :f ORDER BY id"),
                           {"f": False}).scalar()
    AD.record_administration(demo.app, v.nu, v.dose["id"], verified_mrn=v.fahd["mrn"], verified_medication=True,
                             verified_pharmacist_decision=True, outcome="not_given", not_given_reason_id=reason)
    row = demo.audit_rows(action="ai.explain_result")[-1]
    assert '"reason":"service_error"' in row["details"]
    assert verify_chain(demo.admin.engine, demo.admin.hmac_key).ok


def test_H4_client_init_failure_falls_back(demo, monkeypatch):
    AX.clear_cache()

    def boom(cfg):
        raise ImportError("anthropic missing")
    monkeypatch.setattr(AX, "make_client", boom)
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    res = AX.explain(demo.app, v.ph, Cfg, crit["id"])
    assert res.source == "rule_text" and res.reason == "service_error"


# ---------------------------------------------------------------- حماية المفتاح

def test_H5_key_never_in_logs_audit_or_objects(demo, monkeypatch, caplog):
    AX.clear_cache()
    sentinel = "sk-ant-SENTINEL-" + secrets.token_hex(16)
    seen = {}

    def handler(req):
        seen["headers"], seen["body"] = dict(req.headers), req.content.decode()
        import httpx2
        return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "bad"}})
    client = _real_client_with(handler, sentinel)
    monkeypatch.setattr(AX, "make_client", lambda cfg: client)
    cfg = type("C", (), {"ai_api_key": sentinel, "ai_model": "claude-haiku-5-5"})()
    v = Visitor(demo)
    crit = [a for a in RX.get_detail(demo.app, v.ph, v.rx_new["id"])["alerts"] if a["severity"] == "critical"][0]
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("anthropic").setLevel(logging.DEBUG)
        logging.getLogger("httpx2").setLevel(logging.DEBUG)
        res = AX.explain(demo.app, v.ph, cfg, crit["id"])
    assert res.reason == "service_error"
    # anthropic 2.16 يرسل مفتاح API في ترويسة Authorization (Bearer)، وهذا سلوك المكتبة الرسمية
    assert seen["headers"].get("authorization") == f"Bearer {sentinel}"
    assert [k for k, v in seen["headers"].items() if sentinel in v] == ["authorization"]   # في ترويسة واحدة فقط
    assert sentinel not in seen["body"]
    assert sentinel not in caplog.text                                  # ولا في أي سجل، حتى بمستوى DEBUG
    with demo.admin.engine.connect() as c:
        dump = json.dumps([list(r) for r in c.execute(text("SELECT * FROM audit_log"))], ensure_ascii=False, default=str)
    assert sentinel not in dump
    assert sentinel not in repr(res) and sentinel not in json.dumps(res.payload, ensure_ascii=False)
    from hc.config import load_config
    conf = load_config({"HC_ENV": "test", "HC_TEST_DATABASE_URL": "sqlite:///x.db", "HC_TEST_AUDIT_HMAC_KEY": "k" * 40,
                        "HC_DISPLAY_TZ": "Asia/Riyadh", "HC_TEST_AI_API_KEY": sentinel})
    assert sentinel not in repr(conf) and sentinel not in str(conf)


# ---------------------------------------------------------------- D-R6 مع الممرض

def _dr6_setup(demo):
    reg, doc = demo.session("reg.d6", "registration"), demo.session("dr.d6", "doctor")
    ph, nu = demo.session("ph.d6", "pharmacist"), demo.session("rn.d6", "nurse")
    with demo.admin.engine.connect() as c:
        allergen = {r[0]: r[1] for r in c.execute(text("SELECT name, id FROM allergens"))}
        med = c.execute(text("SELECT id, dose_min FROM medications WHERE name = 'دواء-توضيحي-٣'")).mappings().one()
        fq = c.execute(text("SELECT frequency_id FROM medication_frequencies WHERE medication_id = :m LIMIT 1"),
                       {"m": med["id"]}).scalar_one()
    return reg, doc, ph, nu, allergen, med, fq


def test_H6_DR6_normal_path_never_reaches_nurse_by_design(demo):
    """D-R6: حساسية حرجة، تسويتها «إعادة إلزامية». الوصفة لا تُعتمد، فلا جرعات، فلا يراها الممرض. هذا قيد صحيح."""
    reg, doc, ph, nu, allergen, med, fq = _dr6_setup(demo)
    p = P.create_patient(demo.app, reg, full_name="حالة دي آر ستة", age=40, allergy_status="has_allergies",
                         allergen_ids=[allergen["حساسية-توضيحية-٢"]])
    rx = RX.create_prescription(demo.app, doc, patient_id=p["id"], medication_id=med["id"], dose=med["dose_min"],
                                frequency_id=fq, start_at=_start(demo.app), duration_days=1)
    a = [x for x in RX.get_detail(demo.app, ph, rx["prescription_id"])["alerts"] if x["code"] == "D-R6"][0]
    assert a["state"] == "return_only"
    with pytest.raises(Exception):
        RV.approve(demo.app, ph, rx["prescription_id"])
    with pytest.raises(Exception):
        RV.resolve_alert(demo.app, ph, a["id"], evidence={}, note=None)
    assert not [d for d in AD.dose_worklist(demo.app, nu, include_upcoming_hours=48)
                if d["prescription_id"] == rx["prescription_id"]]
    RV.return_to_doctor(demo.app, ph, rx["prescription_id"], note="إعادة إلزامية حسب القاعدة")
    assert RX.get_detail(demo.app, nu, rx["prescription_id"])["status"] == "returned"


def test_H7_DR6_after_approval_is_blocked_at_nurse_without_alert_row(demo):
    """حساسية تُسجَّل بعد اعتماد الوصفة: المحرك يعيد الفحص عند الممرض ويمنع «أُعطيت» برسالة D-R6.
    لا يُنشأ سطر تنبيه لهذه الحالة (رسالة إعادة الفحص)، فلا يظهر زر الشرح لها. هذا قيد في الميزة لا في المحرك."""
    reg, doc, ph, nu, allergen, med, fq = _dr6_setup(demo)
    p = P.create_patient(demo.app, reg, full_name="حالة دي آر ستة لاحقة", age=40, allergy_status="none_known")
    rx = RX.create_prescription(demo.app, doc, patient_id=p["id"], medication_id=med["id"], dose=med["dose_min"],
                                frequency_id=fq, start_at=_start(demo.app), duration_days=1)
    RV.approve(demo.app, ph, rx["prescription_id"])
    cur = P.get_patient(demo.app, reg, p["id"])
    P.set_allergies(demo.app, reg, p["id"], expected_version=cur["row_version"], allergy_status="has_allergies",
                    allergen_ids=[allergen["حساسية-توضيحية-٢"]])
    dose = [d for d in AD.dose_worklist(demo.app, nu, include_upcoming_hours=48)
            if d["prescription_id"] == rx["prescription_id"]][0]
    ctx = AD.dose_context(demo.app, nu, dose["id"])
    assert any("D-R6" in b for b in ctx["blocks"])                     # المحرك يمنع
    alerts = RX.get_detail(demo.app, nu, rx["prescription_id"])
    assert not [a for a in alerts["alerts"] + alerts["incoming_alerts"] if a.get("code") == "D-R6"]   # لا سطر تنبيه
    from hc.db import db_now
    from hc.timefmt import parse_utc
    with demo.admin.engine.connect() as c:
        now = parse_utc(db_now(c))
    if dose["status"] == "due":
        with pytest.raises(AD.Blocked):
            AD.record_administration(demo.app, nu, dose["id"], verified_mrn=p["mrn"], verified_medication=True,
                                     verified_pharmacist_decision=True, outcome="given",
                                     actual_dose=dose["planned_dose"], administered_at=now)
