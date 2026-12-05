"""فحص حي لميزة «اشرح لي هذا التنبيه» بالنموذج الحقيقي عبر Groq: القواعد السبع D-R1..D-R7 × الأدوار الثلاثة (21 طلبًا).

يعمل على قاعدة SQLite مؤقتة ببيانات اصطناعية والقواعد التوضيحية من demo/. لا يتصل بقاعدة منشورة.
المفتاح يُقرأ من متغير البيئة HC_DEMO_GROQ_API_KEY (أو HC_AI_LIVE_KEY) وقت التشغيل فقط، ولا يُكتب في أي ملف ولا يُطبع.
اسم النموذج إلزامي (HC_DEMO_GROQ_MODEL أو HC_AI_LIVE_MODEL) ويُنسخ من قائمة نماذج الحساب (tools/groq_account_check.py).
الطلبات متباعدة (HC_AI_LIVE_PAUSE ثانية، الافتراضي 25) لتبقى تحت حد الرموز في الدقيقة للطبقة المجانية.

    HC_AI_LIVE_KEY=... HC_AI_LIVE_MODEL=... python tools/ai_explain_live_check.py نتيجة.json

الناتج: لكل طلب الشرح أو سبب الرجوع إلى نص القاعدة، لمراجعة بشرية (لا نصيحة علاجية، ومطابقة للقاعدة).
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from sqlalchemy import text  # noqa: E402

from hc import admin_users  # noqa: E402
from hc import ai_explain as AX  # noqa: E402
from hc import patients as P  # noqa: E402
from hc import prescriptions as RX  # noqa: E402
from hc.audit import Ctx  # noqa: E402
from hc.auth import login  # noqa: E402
from hc.db import make_engine  # noqa: E402
from hc.reference import set_policy  # noqa: E402
from hc.rules import load_ruleset  # noqa: E402
from hc.scenarios import _start  # noqa: E402
from hc.schema import init_database  # noqa: E402


def main() -> None:
    key = (os.environ.get("HC_DEMO_GROQ_API_KEY") or os.environ.get("HC_AI_LIVE_KEY", "")).strip()
    if not key:
        sys.exit("ضع المفتاح في متغير البيئة HC_DEMO_GROQ_API_KEY (أو HC_AI_LIVE_KEY)، لا في ملف.")
    model = (os.environ.get("HC_DEMO_GROQ_MODEL") or os.environ.get("HC_AI_LIVE_MODEL", "")).strip()
    if not model:
        sys.exit("ضع معرّف النموذج كما يظهر في حسابكم في HC_AI_LIVE_MODEL (لا نموذج افتراضي).")
    pause = float(os.environ.get("HC_AI_LIVE_PAUSE", "25"))
    out_path = Path(sys.argv[1] if len(sys.argv) > 1 else "ai_explain_live_check.json")
    AX.PER_SCOPE_PER_HOUR = AX.GLOBAL_PER_HOUR = 21   # في هذه الأداة المحلية فقط: 21 طلبًا على قاعدة مؤقتة
    ill = json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8"))
    pol = {k: v for k, v in json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8")).items()
           if not k.startswith("_")}

    tmp = Path(tempfile.mkdtemp())
    eng = make_engine(f"sqlite:///{tmp / 'live.db'}")
    init_database(eng, "demo")
    ctx = Ctx(engine=eng, hmac_key=("live-" + secrets.token_urlsafe(32)).encode(), env="demo", allow_illustrative=True)
    load_ruleset(ctx, ill, operator="live-check")
    for k, v in pol.items():
        set_policy(ctx, operator="live-check", key=k, value=v, synthetic=True)
    pw = "Lc-" + secrets.token_urlsafe(18)
    sess = {}
    for u, r in (("reg.lc", "registration"), ("dr.lc", "doctor"), ("ph.lc", "pharmacist"), ("rn.lc", "nurse")):
        admin_users.create_user(ctx, operator="live-check", username=u, full_name=f"فحص {r}", role=r, password=pw)
        sess[r] = login(ctx, u, pw)

    def med(conn, name):
        m = conn.execute(text("SELECT id, dose_min FROM medications WHERE name = :n"), {"n": name}).mappings().one()
        f = conn.execute(text("SELECT f.id FROM frequencies f JOIN medication_frequencies mf ON mf.frequency_id = f.id"
                              " WHERE mf.medication_id = :m ORDER BY f.id LIMIT 1"), {"m": m["id"]}).scalar_one()
        return m["id"], m["dose_min"], f

    with eng.connect() as c:
        allergen = {r[0]: r[1] for r in c.execute(text("SELECT name, id FROM allergens"))}
    cfg = type("Cfg", (), {"ai_api_key": key, "ai_model": model, "ai_provider": "Groq"})()
    results = []
    for rule in ill["rules"]:
        cond = rule["conditions"][0]
        with eng.connect() as c:
            if rule["type"] == "allergy":
                p = P.create_patient(ctx, sess["registration"], full_name="مريض فحص اصطناعي", age=50,
                                     allergy_status="has_allergies", allergen_ids=[allergen[cond["allergen"]]])
                mid, dose, fq = med(c, cond["medication"])
            else:
                p = P.create_patient(ctx, sess["registration"], full_name="مريض فحص اصطناعي", age=50,
                                     allergy_status="none_known")
                a, da, fa = med(c, cond["medication_a"])
                RX.create_prescription(ctx, sess["doctor"], patient_id=p["id"], medication_id=a, dose=da,
                                       frequency_id=fa, start_at=_start(ctx), duration_days=1)
                mid, dose, fq = med(c, cond["medication_b"])
        rx = RX.create_prescription(ctx, sess["doctor"], patient_id=p["id"], medication_id=mid, dose=dose,
                                    frequency_id=fq, start_at=_start(ctx), duration_days=1)
        alert = [x for x in RX.get_detail(ctx, sess["pharmacist"], rx["prescription_id"])["alerts"]
                 if x["code"] == rule["code"]][0]
        for role in ("doctor", "pharmacist", "nurse"):
            AX._cache.clear()
            if results:
                time.sleep(pause)
            res = AX.explain(ctx, sess[role], cfg, alert["id"], view_rx_id=rx["prescription_id"])
            results.append({"rule": rule["code"], "role": role, "source": res.source, "reason": res.reason,
                            "model": res.model, "text": res.text, "payload_sent": res.payload,
                            "human_review": {"no_clinical_advice": None, "faithful_to_rule": None, "reviewer": None}})
            print(rule["code"], role, res.source, res.reason or "", flush=True)
    out_path.write_text(json.dumps({"provider": AX.PROVIDER, "model": model, "results": results}, ensure_ascii=False, indent=2), "utf-8")
    ok = sum(r["source"] == "ai" for r in results)
    print(f"{ok}/{len(results)} شرح اجتاز المدقق؛ الباقي عُرض فيه نص القاعدة. الناتج: {out_path}")


if __name__ == "__main__":
    main()
