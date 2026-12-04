"""فحص حساب Groq قبل أي اختبار ببيانات التطبيق: ما النماذج المتاحة فعليًا، وما حدودها الحالية.

لا يرسل أي بيانات من التطبيق. المفتاح من متغير البيئة HC_AI_LIVE_KEY فقط، ولا يُطبع ولا يُكتب.

    HC_AI_LIVE_KEY=... python tools/groq_account_check.py            # قائمة النماذج (GET /openai/v1/models، بلا رموز)
    HC_AI_LIVE_KEY=... python tools/groq_account_check.py <نموذج>    # + طلب واحد بكلمة «ping» لقراءة ترويسات الحدود

ملاحظة: إعداد Zero Data Retention لا يظهر عبر الواجهة البرمجية؛ يُتحقق منه في
console.groq.com/settings/data-controls بلقطة شاشة. وخطة الحساب (Free) تُتحقق من صفحة الفوترة في اللوحة.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from hc import ai_explain as AX  # noqa: E402

LIMIT_HEADERS = ("x-ratelimit-limit-requests", "x-ratelimit-remaining-requests", "x-ratelimit-reset-requests",
                 "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens")


def main() -> None:
    key = os.environ.get("HC_AI_LIVE_KEY", "").strip()
    if not key.startswith("gsk_"):
        sys.exit("ضع مفتاح Groq (يبدأ بـ gsk_) في متغير البيئة HC_AI_LIVE_KEY.")
    import groq
    c = groq.Groq(api_key=key, base_url=AX.API_BASE_URL, timeout=AX.TIMEOUT_SECONDS, max_retries=0)
    models = [{"id": m.id, "owned_by": getattr(m, "owned_by", None), "active": getattr(m, "active", None),
               "context_window": getattr(m, "context_window", None)} for m in c.models.list().data]
    report = {"provider": AX.PROVIDER, "models": sorted(models, key=lambda m: m["id"])}
    if len(sys.argv) > 1:
        model = sys.argv[1]
        raw = c.chat.completions.with_raw_response.create(
            model=model, max_completion_tokens=8, service_tier=AX.SERVICE_TIER,
            messages=[{"role": "user", "content": "ping"}])
        report["limits_for"] = model
        report["limit_headers"] = {h: raw.headers.get(h) for h in LIMIT_HEADERS}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
