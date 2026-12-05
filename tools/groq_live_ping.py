"""اختبار اتصال حي ومستقل بـ Groq (بلا Mock)، ويشخّص مكان الفشل خطوة بخطوة.

يقرأ المفتاح والنموذج من متغيري البيئة فقط:
    HC_DEMO_GROQ_API_KEY   (لا يُطبع ولا يُكتب في أي ملف؛ يُنقّح من كل رسالة خطأ)
    HC_DEMO_GROQ_MODEL     (معرّف النموذج كما يظهر في حسابكم، مثل qwen/qwen3.8-27b)

يرسل طلبًا بسيطًا بلا أي بيانات مرضى ("Reply with the single word OK.") ويطبع نتيجة كل مرحلة:
  1. Python: الإصدار والمسار (إن لم يصل التشغيل إلى هنا فالمنع من نظام التشغيل قبل Python؛ انظر الأسفل).
  2. المكتبات: ssl، وgroq (المكتبة التي يستخدمها التطبيق).
  3. DNS لـ api.groq.com.
  4. اتصال TLS بالمنفذ 443 (يكشف اعتراض الشهادات من وكيل أو برنامج حماية).
  5. GET /openai/v1/models بالمفتاح عبر مكتبة Python القياسية (يكشف 401 مفتاح، 403 حساب/منطقة، 429 حد).
  6. هل النموذج المحدد موجود ومفعّل في حسابكم.
  7. POST /openai/v1/chat/completions طلب بسيط عبر مكتبة Python القياسية.
  8. الطلب نفسه عبر عميل التطبيق الفعلي (hc.ai_explain.GroqClient، مكتبة groq الرسمية وإعدادات التطبيق).

لا يشغّل التطبيق ولا يلمس أي قاعدة بيانات. خطوة 8 فقط تستورد كود التطبيق.

    # Windows (PowerShell) — يُدخل المفتاح دون أن يظهر على الشاشة ولا يُحفظ في سجل الأوامر:
    $env:HC_DEMO_GROQ_API_KEY = Read-Host -MaskInput "Groq key"
    $env:HC_DEMO_GROQ_MODEL = "qwen/qwen3.8-27b"
    python tools\\groq_live_ping.py --json groq_ping_result.json

    # Linux/macOS:
    read -rs HC_DEMO_GROQ_API_KEY && export HC_DEMO_GROQ_API_KEY HC_DEMO_GROQ_MODEL=qwen/qwen3.8-27b
    python tools/groq_live_ping.py --json groq_ping_result.json

رمز الخروج 0 فقط إذا نجح الطلب الحقيقي (المرحلة 7 أو 8). ملف JSON الناتج منقّح وآمن للمشاركة.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import socket
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

HOST = "api.groq.com"
BASE = f"https://{HOST}/openai/v1"
PROMPT = "Reply with the single word OK."
TIMEOUT = 20

_KEY = ""


def redact(s) -> str:
    s = str(s)
    if _KEY:
        s = s.replace(_KEY, "<KEY>")
    s = re.sub(r"gsk_[A-Za-z0-9]{6,}", "gsk_<redacted>", s)
    s = re.sub(r"(?i)(authorization:?\s*bearer\s+)\S+", r"\1<redacted>", s)
    return s


def err_info(e: BaseException) -> dict:
    d = {"type": f"{type(e).__module__}.{type(e).__name__}", "message": redact(e)[:600]}
    for attr in ("errno", "winerror", "strerror", "reason", "code", "status_code", "verify_message"):
        v = getattr(e, attr, None)
        if v is not None and not callable(v):
            d[attr] = redact(v)[:300]
    cause = e.__cause__ or e.__context__
    if cause is not None:
        d["cause"] = f"{type(cause).__module__}.{type(cause).__name__}: {redact(cause)[:300]}"
    return d


def classify(stage: str, info: dict, http_status: int | None = None) -> str:
    """تصنيف مبني على نوع الخطأ الفعلي فقط؛ «غير محدد» حين لا يكفي الدليل."""
    t, m = info.get("type", ""), info.get("message", "").lower()
    if http_status == 401:
        return "Groq: المفتاح مرفوض (401) — مفتاح خاطئ أو محذوف أو منسوخ ناقصًا"
    if http_status == 403:
        return "Groq: الوصول ممنوع (403) — قيد على الحساب/المنظمة/المنطقة أو شبكة تمنع الطلب"
    if http_status == 404:
        return "Groq: غير موجود (404) — النموذج غير متاح لهذا الحساب أو مسار خاطئ"
    if http_status == 429:
        return "Groq: حد الطلبات/الرموز (429) — أعد المحاولة بعد دقيقة"
    if http_status and http_status >= 500:
        return f"Groq: خطأ في الخدمة ({http_status})"
    if "gaierror" in t or "getaddrinfo" in m or "name or service not known" in m or "11001" in m:
        return "الشبكة: تعذّر حل اسم api.groq.com (DNS) — لا إنترنت، أو DNS/جدار حماية يمنع النطاق"
    if "SSLCertVerificationError" in t or "certificate verify failed" in m:
        return ("الشبكة/الحماية: شهادة TLS غير موثوقة — غالبًا وكيل أو برنامج حماية يعترض HTTPS بشهادته "
                "(Python لا يقرأ مخزن شهادات Windows تلقائيًا)")
    if "ssl" in t.lower():
        return "الشبكة: فشل مصافحة TLS"
    if "ConnectionRefused" in t or "10061" in m:
        return "الشبكة: الاتصال مرفوض (جدار حماية أو وكيل)"
    if "timeout" in t.lower() or "timed out" in m or "10060" in m:
        return "الشبكة: انتهت المهلة (جدار حماية يسقط الاتصال، أو شبكة بطيئة/محجوبة)"
    if "ConnectionReset" in t or "10054" in m:
        return "الشبكة: قُطع الاتصال (وكيل أو جدار حماية أو برنامج حماية)"
    if "proxy" in m or "407" in m:
        return "الشبكة: يتطلب وكيلًا (Proxy) أو يرفضه"
    if "PermissionError" in t or "Access is denied" in info.get("message", "") or info.get("winerror") in ("5", 5):
        return "Windows: رُفض الوصول (صلاحيات أو سياسة أمان) — راجع رسالة النظام الأصلية"
    if "ImportError" in t or "ModuleNotFoundError" in t:
        return "Python: مكتبة غير مثبتة أو منع تحميلها — شغّل pip install -r requirements.txt"
    if "DLL load failed" in info.get("message", "") or "OSError" in t and "dll" in m:
        return "Windows/Python: تعذّر تحميل مكتبة أصلية (DLL) — قد تكون سياسة التحكم بالتطبيقات أو تثبيت ناقص"
    return "غير محدد بالدليل المتاح — انظر type وmessage"


def http(method: str, url: str, body: dict | None = None) -> tuple[int, dict | str, float]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {_KEY}", "Content-Type": "application/json",
        "User-Agent": "hc-groq-live-ping/1"})
    ctx = ssl.create_default_context()
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    dt = time.monotonic() - t0
    try:
        return status, json.loads(raw), dt
    except ValueError:
        return status, redact(raw)[:500], dt


def main() -> int:
    global _KEY
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="مسار ملف النتيجة المنقّحة")
    ap.add_argument("--skip-app-client", action="store_true", help="تخطي المرحلة 8 (عميل التطبيق)")
    args = ap.parse_args()

    report: dict = {"tool": "groq_live_ping", "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "stages": []}

    def stage(name: str, ok: bool, **kw) -> None:
        kw = {k: v for k, v in kw.items() if v is not None}
        report["stages"].append({"stage": name, "ok": ok, **kw})
        mark = "OK  " if ok else "FAIL"
        extra = kw.get("diagnosis") or kw.get("detail") or ""
        print(f"[{mark}] {name}" + (f" — {extra}" if extra else ""), flush=True)
        if not ok and "error" in kw:
            print("       " + json.dumps(kw["error"], ensure_ascii=False), flush=True)

    # 1. Python
    stage("1. Python", True, detail=f"{platform.python_version()} {platform.system()} {platform.release()}",
          executable=sys.executable, venv=sys.prefix != getattr(sys, "base_prefix", sys.prefix),
          proxy_env={k: bool(os.environ.get(k)) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "NO_PROXY")})

    key = os.environ.get("HC_DEMO_GROQ_API_KEY", "")
    model = os.environ.get("HC_DEMO_GROQ_MODEL", "").strip()
    _KEY = key.strip()
    key_ok = bool(_KEY) and _KEY == key and _KEY.startswith("gsk_") and len(_KEY) >= 20 and " " not in _KEY
    stage("0. المتغيرات", key_ok and bool(model),
          detail=("المفتاح موجود (gsk_…، الطول %d)" % len(_KEY)) if _KEY else "HC_DEMO_GROQ_API_KEY غير موجود",
          key_format_ok=key_ok, key_has_surrounding_spaces=(key != key.strip()) if key else None,
          model=model or "HC_DEMO_GROQ_MODEL غير موجود")
    if not (_KEY and model):
        return finish(report, args, 2)

    # 2. المكتبات
    stage("2a. ssl", True, detail=ssl.OPENSSL_VERSION)
    try:
        import groq  # noqa: F401
        stage("2b. مكتبة groq", True, detail=getattr(groq, "__version__", "?"))
    except BaseException as e:  # noqa: BLE001
        info = err_info(e)
        stage("2b. مكتبة groq", False, error=info, diagnosis=classify("import", info))

    # مع وكيل (HTTPS_PROXY) يمر الطلب عبر الوكيل، فلا يكفي فشل DNS/TLS المباشر للحكم؛ نكمل إلى طلب HTTP.
    via_proxy = bool(urllib.request.getproxies().get("https"))
    # 3. DNS
    try:
        addrs = sorted({a[4][0] for a in socket.getaddrinfo(HOST, 443, proto=socket.IPPROTO_TCP)})
        stage("3. DNS", True, detail=", ".join(addrs[:4]))
    except BaseException as e:  # noqa: BLE001
        info = err_info(e)
        stage("3. DNS", False, error=info, diagnosis=classify("dns", info)
              + (" (يوجد وكيل HTTPS؛ نكمل عبره)" if via_proxy else ""))
        if not via_proxy:
            return finish(report, args, 3)

    # 4. TLS
    try:
        if via_proxy and report["stages"][-1]["stage"] == "3. DNS" and not report["stages"][-1]["ok"]:
            raise ConnectionError("تخطي TLS المباشر: DNS المباشر فشل والطلب سيمر عبر الوكيل")
        ctx = ssl.create_default_context()
        with socket.create_connection((HOST, 443), timeout=TIMEOUT) as raw:
            with ctx.wrap_socket(raw, server_hostname=HOST) as tls:
                cert = tls.getpeercert()
                issuer = dict(x[0] for x in cert.get("issuer", ()))
                stage("4. TLS", True, detail=f"{tls.version()} · issuer: {issuer.get('organizationName', '?')}")
    except BaseException as e:  # noqa: BLE001
        info = err_info(e)
        stage("4. TLS", False, error=info, diagnosis=classify("tls", info)
              + (" (يوجد وكيل HTTPS؛ نكمل عبره)" if via_proxy else ""))
        if not via_proxy:
            return finish(report, args, 4)

    # 5-6. قائمة النماذج
    try:
        status, body, dt = http("GET", f"{BASE}/models")
        if status != 200:
            stage("5. GET /models", False, http_status=status, seconds=round(dt, 2),
                  error={"body": redact(json.dumps(body, ensure_ascii=False))[:500]},
                  diagnosis=classify("models", {}, status))
            return finish(report, args, 5)
        ids = {m.get("id"): m for m in body.get("data", [])}
        stage("5. GET /models", True, http_status=status, seconds=round(dt, 2), detail=f"{len(ids)} نموذج في الحساب")
        m = ids.get(model)
        if m is None or m.get("active") is False:
            near = sorted(i for i in ids if i and model.split("/")[-1].split("-")[0] in i)[:8]
            stage("6. النموذج في الحساب", False, diagnosis="Groq: النموذج غير موجود أو غير مفعّل في هذا الحساب",
                  detail=f"{model} غير موجود", similar_ids=near)
            return finish(report, args, 6)
        stage("6. النموذج في الحساب", True, detail=model, context_window=m.get("context_window"))
    except BaseException as e:  # noqa: BLE001
        info = err_info(e)
        stage("5. GET /models", False, error=info, diagnosis=classify("models", info))
        return finish(report, args, 5)

    # 7. طلب بسيط عبر مكتبة Python القياسية
    real_ok = False
    body = {"model": model, "messages": [{"role": "user", "content": PROMPT}], "max_completion_tokens": 64,
            "temperature": 0}
    if model == "qwen/qwen3.8-27b":
        body |= {"reasoning_format": "hidden", "reasoning_effort": "none"}
    elif model.startswith("qwen/"):
        body |= {"reasoning_format": "hidden"}
    try:
        status, resp, dt = http("POST", f"{BASE}/chat/completions", body)
        if status == 200:
            text = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            real_ok = True
            stage("7. chat/completions (stdlib)", True, http_status=status, seconds=round(dt, 2),
                  detail=f"الرد: {redact(text.strip())[:80]!r}", response_model=resp.get("model"),
                  usage=resp.get("usage", {}).get("total_tokens"), request_id=resp.get("id"))
        else:
            stage("7. chat/completions (stdlib)", False, http_status=status, seconds=round(dt, 2),
                  error={"body": redact(json.dumps(resp, ensure_ascii=False))[:500]},
                  diagnosis=classify("chat", {}, status))
    except BaseException as e:  # noqa: BLE001
        info = err_info(e)
        stage("7. chat/completions (stdlib)", False, error=info, diagnosis=classify("chat", info))

    # 8. عميل التطبيق الفعلي
    if not args.skip_app_client:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from hc.ai_explain import GroqClient
            t0 = time.monotonic()
            out = GroqClient(_KEY, model).complete("Answer in one word.", PROMPT)
            real_ok = True
            stage("8. عميل التطبيق (groq SDK)", True, seconds=round(time.monotonic() - t0, 2),
                  detail=f"الرد: {redact(out)[:80]!r}")
        except BaseException as e:  # noqa: BLE001
            info = err_info(e)
            stage("8. عميل التطبيق (groq SDK)", False, error=info, diagnosis=classify("sdk", info),
                  trace_tail=redact("".join(traceback.format_exception_only(type(e), e)))[-400:])
    return finish(report, args, 0 if real_ok else 7)


def finish(report: dict, args, code: int) -> int:
    report["exit_code"] = code
    report["real_request_succeeded"] = code == 0
    print("\nالنتيجة:", "نجح طلب حقيقي إلى Groq." if code == 0 else f"لم ينجح طلب حقيقي (رمز {code}).", flush=True)
    if args.json:
        txt = redact(json.dumps(report, ensure_ascii=False, indent=2))
        assert not _KEY or _KEY not in txt
        Path(args.json).write_text(txt, "utf-8")
        print("الملف المنقّح:", args.json)
    return code


if __name__ == "__main__":
    sys.exit(main())
