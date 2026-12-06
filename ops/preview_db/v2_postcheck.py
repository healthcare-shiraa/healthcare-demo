"""التحقق بعد ربط تطبيق المعاينة في Streamlit بالقاعدة الجديدة. قراءة فقط.

    python ops/preview_db/v2_postcheck.py   (يتطلب MIGRATION_LAST_SEQ: آخر سطر كتبه النقل)

يثبت أن التطبيق نفسه يوقّع بالمفتاح K: بعد دخول تجريبي واحد من التطبيق يجب أن يوجد سطر كتبه التطبيق بعد
آخر سطر للنقل، وأن تبقى السلسلة كلها مثبتة بالمفتاح K وحده. لو قرأ Streamlit المفتاح بصيغة مختلفة لفشل هذا الفحص.
"""
from __future__ import annotations

import sys
from collections import Counter

from common import Abort, Report, load_secrets
from v2 import GENESIS_ACTION, V2_PREFIX, audit_actions, chain_ok, env_int, key_problems

from hc.audit import GENESIS_HASH  # noqa: E402
from hc.db import make_engine  # noqa: E402


def main() -> int:
    rep = Report("القاعدة الجديدة: التحقق بعد ربط التطبيق")
    try:
        dst = load_secrets(V2_PREFIX, "healthcare-preview")
        last_mig = env_int("MIGRATION_LAST_SEQ")
    except Abort as e:
        rep.check("المدخلات موجودة", False, str(e))
        return rep.finish()
    rep.check("مفتاح K بالصيغة المقبولة", not key_problems(dst.hmac_key))
    eng = make_engine(dst.admin_url)
    try:
        r = chain_ok(eng, dst.hmac_key)
        rows = audit_actions(eng)
        rep.check("السلسلة كلها مثبتة بالمفتاح K وحده", r.ok,
                  f"ok={r.ok} count={r.count} problems={len(r.problems)}")
        for p in list(r.problems)[:5]:
            rep.note(f"- {p}")
        rep.check("السطر الأول هو سطر البداية", bool(rows) and rows[0]["action"] == GENESIS_ACTION
                  and rows[0]["prev_hash"] == GENESIS_HASH)
        app_rows = [x for x in rows if x["seq"] > last_mig]
        by_app = [x for x in app_rows if x["actor_type"] in ("user", "anonymous")]
        rep.check("التطبيق كتب سطرًا واحدًا على الأقل بعد النقل (دخول تجريبي)", bool(by_app),
                  f"{len(app_rows)} سطرًا بعد seq={last_mig}: " + ", ".join(
                      f"{k}={v}" for k, v in sorted(Counter(x["action"] for x in app_rows).items())))
        rep.check("أسطر التطبيق موقّعة بالمفتاح K (التطبيق يقرأ المفتاح نفسه)", r.ok and bool(by_app))
    except Exception as e:  # noqa: BLE001
        rep.check("قراءة القاعدة الجديدة", False, f"{type(e).__name__}: {dst.clean(e)}")
    finally:
        eng.dispose()
    if rep.failed:
        rep.note("**لا تستخدمي القاعدة الجديدة.** إن فشل توقيع أسطر التطبيق: قارني صيغة المفتاح في أسرار Streamlit"
                 " (بين علامتي تنصيص، دون مسافات) بالسر PREVIEW_V2_AUDIT_HMAC_KEY (القيمة وحدها).")
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())
