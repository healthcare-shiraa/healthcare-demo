"""فحص حي لـ «اشرح لي هذا التنبيه» داخل واجهة Streamlit الفعلية، بمزوّد Groq الحقيقي (بلا Mock).

ما يفعله:
  1. ينشئ قاعدة SQLite مؤقتة ببيانات اصطناعية وقواعد العرض التوضيحية D-R1..D-R7 (من demo/)، ويُنشئ لكل قاعدة
     وصفة اصطناعية تطلق تنبيهها الحقيقي من محرك القواعد. لا يتصل بأي قاعدة منشورة.
  2. يشغّل app.py نفسه عبر Streamlit AppTest (الكود نفسه الذي يعمل في المتصفح)، ويدخل بحساب صيدلي،
     ويفتح «قائمة المراجعة»، ويضغط زر «اشرح لي هذا التنبيه» لكل قاعدة من السبع (7 طلبات حقيقية إلى Groq،
     ضمن حد التطبيق 10 طلبات في الساعة لكل نطاق؛ لا تُرفع الحدود).
  3. يتحقق: ظهور الزر، وصول الطلب إلى Groq وعودة رد (سطر ai.explain_result في سجل التدقيق)، ظهور شرح مولَّد
     فعليًا موسومًا باسم المزوّد والنموذج، اجتياز المدقق، بقاء أزرار قرار الصيدلي، وعدم تغيّر أي جدول سريري.
  4. فحص فشل حقيقي (بلا Mock): تشغيل ثانٍ باسم نموذج غير موجود؛ Groq يرد بقائمة النماذج، فيعرض التطبيق
     نص القاعدة الأصلي بدل الشرح.

المفتاح والنموذج من متغيرات البيئة فقط (لا يُطبع المفتاح ولا يُكتب في أي ملف):
    HC_DEMO_GROQ_API_KEY, HC_DEMO_GROQ_MODEL
    python tools/ai_explain_streamlit_live_check.py --out streamlit_live_check.json [--lang ar|en] [--pause 25]

ملاحظة عن البيئة: إعدادات demo تتطلب PostgreSQL، وقواعد العرض التوضيحية تُحمَّل في demo فقط. لذلك تُزرع
القاعدة المؤقتة (المهيأة لبيئة dev على SQLite) عبر سياق يسمح بالقواعد التوضيحية كما في
tools/ai_explain_live_check.py، ثم تُشغَّل الواجهة عليها بإعدادات dev. الكود الذي يُختبر (العرض، والزر، والاتصال، والمدقق، والرجوع) هو نفسه في البيئتين؛ والتحقق النهائي
المطلوب يبقى طلبًا حقيقيًا على الموقع المنشور.

الناتج JSON منقّح فيه لكل قاعدة: الشرح أو سبب الرجوع، ونص القاعدة، وحقول فارغة للمراجعة السريرية.
"""
from __future__ import annotations

import argparse
import json
import os
import re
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
from hc.i18n import set_lang, tr  # noqa: E402
from hc.reference import set_policy  # noqa: E402
from hc.rules import load_ruleset  # noqa: E402
from hc.scenarios import _start  # noqa: E402
from hc.schema import init_database  # noqa: E402

_KEY = ""
SKIP_TABLES = {"audit_log", "meta"}          # الشرح يكتب في سجل التدقيق فقط
BAD_MODEL = "hc-live-check/model-that-does-not-exist"


def redact(s) -> str:
    s = str(s)
    if _KEY:
        s = s.replace(_KEY, "<KEY>")
    return re.sub(r"gsk_[A-Za-z0-9]{6,}", "gsk_<redacted>", s)


def seed(tmp: Path):
    ill = json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8"))
    pol = {k: v for k, v in json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8")).items()
           if not k.startswith("_")}
    url = f"sqlite:///{tmp / 'live_ui.db'}"
    eng = make_engine(url)
    init_database(eng, "dev")          # القاعدة تُهيأ لبيئة dev التي تعمل بها الواجهة على SQLite
    hmac_key = "live-ui-" + secrets.token_urlsafe(32)
    ctx = Ctx(engine=eng, hmac_key=hmac_key.encode(), env="demo", allow_illustrative=True)
    load_ruleset(ctx, ill, operator="live-ui-check")
    for k, v in pol.items():
        set_policy(ctx, operator="live-ui-check", key=k, value=v, synthetic=True)
    pw = "Lu-" + secrets.token_urlsafe(18)
    sess = {}
    for u, r in (("reg.lu", "registration"), ("dr.lu", "doctor"), ("ph.lu", "pharmacist"), ("rn.lu", "nurse")):
        admin_users.create_user(ctx, operator="live-ui-check", username=u, full_name=f"فحص {r}", role=r, password=pw)
        sess[r] = login(ctx, u, pw)

    def med(conn, name):
        m = conn.execute(text("SELECT id, dose_min FROM medications WHERE name = :n"), {"n": name}).mappings().one()
        f = conn.execute(text("SELECT f.id FROM frequencies f JOIN medication_frequencies mf ON mf.frequency_id = f.id"
                              " WHERE mf.medication_id = :m ORDER BY f.id LIMIT 1"), {"m": m["id"]}).scalar_one()
        return m["id"], m["dose_min"], f

    with eng.connect() as c:
        allergen = {r[0]: r[1] for r in c.execute(text("SELECT name, id FROM allergens"))}
    alerts = {}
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
        a = [x for x in RX.get_detail(ctx, sess["pharmacist"], rx["prescription_id"])["alerts"]
             if x["code"] == rule["code"]][0]
        alerts[a["id"]] = {"code": rule["code"], "rx": rx["prescription_id"], "severity": a["severity"]}
    return url, hmac_key, pw, eng, alerts


def snapshot(eng) -> dict:
    from sqlalchemy import inspect
    out = {}
    with eng.connect() as c:
        for t in sorted(inspect(eng).get_table_names()):
            if t in SKIP_TABLES:
                continue
            out[t] = [tuple(str(v) for v in r) for r in c.execute(text(f'SELECT * FROM "{t}"'))]
    return out


def make_app(url, hmac_key, model, lang):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_resource.clear()
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
    for k, v in {"HC_ENV": "dev", "HC_DEV_DATABASE_URL": url, "HC_DEV_AUDIT_HMAC_KEY": hmac_key,
                 "HC_DISPLAY_TZ": "Asia/Riyadh", "HC_DEV_AI_PROVIDER": "groq",
                 "HC_DEV_GROQ_API_KEY": _KEY, "HC_DEV_GROQ_MODEL": model}.items():
        at.secrets[k] = v                     # في الذاكرة فقط؛ لا يُكتب ملف أسرار
    at.session_state["lang"] = lang
    return at


def align(at, lang):
    set_lang(lang)
    for kind in ("radio", "selectbox"):
        for w in getattr(at, kind):
            if w.key == "ph_rx":
                continue
            try:
                w.format_func = lambda v: tr(v) if isinstance(v, str) else str(v)
            except Exception:  # noqa: BLE001
                pass


def login_pharmacist(at, pw, lang):
    at.run()
    set_lang(lang)
    at.text_input[0].input("ph.lu")
    at.text_input[1].input(pw)
    [b for b in at.button if b.label == tr("دخول")][0].click().run()
    if at.exception:
        raise RuntimeError(redact(at.exception))
    align(at, lang)
    [r for r in at.radio if r.label == tr("القسم")][0].set_value("قائمة المراجعة").run()
    if at.exception:
        raise RuntimeError(redact(at.exception))


def ai_blocks(at) -> list[str]:
    return [str(m.value) for m in at.markdown if 'class="hc-ai' in str(m.value)]


def strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s).replace("&quot;", '"').replace("&amp;", "&").strip()


def click_explain(at, alert_id, rx_id, lang):
    """يختار وصفة التنبيه في «الوصفة قيد المراجعة» ثم يضغط زر الشرح. يعيد (الزر ظهر؟، الكتلة الجديدة، أزرار القرار)."""
    align(at, lang)
    at.selectbox(key="ph_rx").set_value(rx_id).run()
    if at.exception:
        raise RuntimeError(redact(at.exception))
    btns = [b for b in at.button if b.key == f"ai_ph_{alert_id}_btn"]
    if not btns:
        return False, None, []
    before = set(ai_blocks(at))
    align(at, lang)
    btns[0].click().run()
    if at.exception:
        raise RuntimeError(redact(at.exception))
    new = [b for b in ai_blocks(at) if b not in before] or ai_blocks(at)
    decisions = [b.label for b in at.button if b.label in (tr("اعتماد الوصفة"), tr("إعادة للطبيب"))]
    return True, (new[-1] if new else None), decisions


def last_result(eng) -> dict:
    with eng.connect() as c:
        d = c.execute(text("SELECT details FROM audit_log WHERE action = 'ai.explain_result' ORDER BY seq DESC LIMIT 1")
                      ).scalar_one_or_none()
    return json.loads(d) if d else {}


def main() -> int:
    global _KEY
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="streamlit_live_check.json")
    ap.add_argument("--lang", default="ar", choices=("ar", "en"))
    ap.add_argument("--pause", type=float, default=25.0, help="ثوانٍ بين الطلبات (حد الرموز في الدقيقة للطبقة المجانية)")
    ap.add_argument("--rules", default="", help="رموز مفصولة بفواصل للاقتصار عليها، مثل D-R1,D-R6")
    args = ap.parse_args()
    _KEY = os.environ.get("HC_DEMO_GROQ_API_KEY", "").strip()
    model = os.environ.get("HC_DEMO_GROQ_MODEL", "").strip()
    if not _KEY or not model:
        print("ضع HC_DEMO_GROQ_API_KEY وHC_DEMO_GROQ_MODEL في متغيرات البيئة (لا في ملف).")
        return 2

    tmp = Path(tempfile.mkdtemp())
    url, hmac_key, pw, eng, alerts = seed(tmp)
    wanted = {c.strip() for c in args.rules.split(",") if c.strip()}
    targets = [(aid, a) for aid, a in alerts.items() if not wanted or a["code"] in wanted]
    print(f"زُرعت {len(alerts)} تنبيهات اصطناعية: " + ", ".join(a["code"] for a in alerts.values()), flush=True)
    before = snapshot(eng)

    report = {"tool": "ai_explain_streamlit_live_check", "provider": "Groq", "model": model, "lang": args.lang,
              "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "results": [], "failure_check": None}

    at = make_app(url, hmac_key, model, args.lang)
    login_pharmacist(at, pw, args.lang)
    for n, (aid, a) in enumerate(targets):
        if n:
            time.sleep(args.pause)
        AX.clear_cache()
        t0 = time.monotonic()
        shown, block, decisions = click_explain(at, aid, a["rx"], args.lang)
        dt = round(time.monotonic() - t0, 1)
        res = last_result(eng)
        kind = ("none" if block is None else "fallback_rule_text" if 'hc-ai fb' in block
                else "fake_model" if "fake" in block.lower() or "وهمي" in block else "ai")
        body = strip_html(block or "")
        forbidden = [p for p in (AX.FORBIDDEN_PATTERNS if args.lang == "ar" else AX.FORBIDDEN_PATTERNS_EN)
                     if re.search(p, body, re.I)] if kind == "ai" else []
        row = {"rule": a["code"], "severity": a["severity"], "button_shown": shown, "displayed": kind,
               "audit_result": {k: res.get(k) for k in ("result", "reason", "error_type", "provider", "model", "lang",
                                                        "cached")},
               "reached_groq_and_answered": res.get("result") == "ai" and not res.get("cached"),
               "validator_passed": res.get("result") == "ai" and kind == "ai" and not forbidden,
               "independent_forbidden_matches": forbidden,
               "decision_buttons_still_present": decisions, "seconds": dt, "displayed_text": redact(body)[:3000],
               "human_review": {"no_clinical_advice": None, "faithful_to_rule": None, "reviewer": None}}
        report["results"].append(row)
        print(f"{a['code']}: الزر={'نعم' if shown else 'لا'} · المعروض={kind} · "
              f"السجل={res.get('result')}/{res.get('reason') or '-'}"
              + (f" ({res.get('error_type')})" if res.get("error_type") else "") + f" · {dt}s", flush=True)

    after_ok = snapshot(eng) == before
    report["clinical_state_unchanged"] = after_ok
    print("الجداول السريرية لم تتغير:", after_ok, flush=True)

    # فشل حقيقي: نموذج غير موجود في الحساب → يعرض التطبيق نص القاعدة الأصلي
    time.sleep(args.pause)
    AX.clear_cache()
    bad = make_app(url, hmac_key, BAD_MODEL, args.lang)
    login_pharmacist(bad, pw, args.lang)
    aid, a = targets[0]
    shown, block, decisions = click_explain(bad, aid, a["rx"], args.lang)
    res = last_result(eng)
    body = strip_html(block or "")
    report["failure_check"] = {
        "model": BAD_MODEL, "rule": a["code"], "button_shown": shown,
        "displayed": "fallback_rule_text" if block and "hc-ai fb" in block else ("none" if not block else "other"),
        "rule_text_shown": a["code"] in body, "audit_result": {k: res.get(k) for k in ("result", "reason", "error_type")},
        "decision_buttons_still_present": decisions, "displayed_text": redact(body)[:1500]}
    report["clinical_state_unchanged_after_failure_check"] = snapshot(eng) == before
    print(f"فحص الفشل ({BAD_MODEL}): المعروض={report['failure_check']['displayed']} · "
          f"السبب={res.get('reason')}", flush=True)

    ok = sum(r["reached_groq_and_answered"] and r["validator_passed"] for r in report["results"])
    report["summary"] = {"ai_explanations_shown": ok, "requests": len(report["results"]),
                         "real_success": ok > 0}
    txt = redact(json.dumps(report, ensure_ascii=False, indent=2))
    assert _KEY not in txt
    Path(args.out).write_text(txt, "utf-8")
    print(f"\n{ok}/{len(report['results'])} شرح حقيقي ظهر في الواجهة واجتاز المدقق. الناتج: {args.out}")
    print("ملاحظة: نجاح هذا الفحص محلي؛ الشرط النهائي طلب حقيقي على الموقع المنشور ومراجعة سريرية للشروح.")
    return 0 if ok == len(report["results"]) and after_ok else 1


if __name__ == "__main__":
    sys.exit(main())
