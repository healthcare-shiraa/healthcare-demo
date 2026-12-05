"""التحقق بعد تحديث المخطط. قراءة فقط. يقارن بالحالة المحفوظة قبل التحديث (EXPECTED_STATE).

    python ops/preview_db/postcheck.py
"""
from __future__ import annotations

import json
import os
import sys

from common import (NEW_TABLES, NEW_TRIGGERS, Abort, Report, audit_summary, expected_grants, load_secrets,
                    role_grants, table_fingerprints)

from sqlalchemy import text  # noqa: E402

from hc.audit import verify_chain  # noqa: E402
from hc.config import load_config  # noqa: E402
from hc.db import check_db_env, make_engine  # noqa: E402
from hc.schema import APP_GRANTS, missing_tables  # noqa: E402


def main() -> int:
    rep = Report("التحقق بعد التحديث")
    try:
        before = json.loads(os.environ.get("EXPECTED_STATE") or "")
    except json.JSONDecodeError:
        before = None
    if not before:
        rep.check("حالة ما قبل التحديث متاحة", False, "EXPECTED_STATE فارغ")
        return rep.finish()
    try:
        sec = load_secrets()
    except Abort as e:
        rep.check("الأسرار موجودة", False, str(e))
        return rep.finish()

    admin = make_engine(sec.admin_url)
    try:
        # 1) ما يفعله التطبيق عند بدء تشغيله (app.py: get_runtime) بإعدادات التطبيق وحدها
        cfg = load_config({"HC_ENV": "demo", "HC_DISPLAY_TZ": "Asia/Aden",
                           "HC_DEMO_DATABASE_URL": sec.app_url, "HC_DEMO_AUDIT_HMAC_KEY": sec.hmac_key})
        app = make_engine(cfg.database_url)
        try:
            check_db_env(app, cfg.env)
            miss = missing_tables(app)
            rep.check("بدء التطبيق: لا جداول ناقصة (بحساب التطبيق)", miss == [], ", ".join(miss) or "لا شيء ناقص")
            with app.connect() as c:
                c.exec_driver_sql("SET TRANSACTION READ ONLY")
                counts = {t: c.execute(text(f'SELECT count(*) FROM "{t}"')).scalar_one() for t in NEW_TABLES}
                nulls, total = c.execute(text(
                    "SELECT count(*) FILTER (WHERE space_id IS NULL), count(*) FROM patients")).one()
            rep.check("حساب التطبيق يقرأ الجداول الجديدة وهي فارغة", all(v == 0 for v in counts.values()),
                      ", ".join(f"{k}={v}" for k, v in counts.items()))
            rep.check("كل المرضى الحاليين بيانات فريق (space_id فارغ)", nulls == total, f"{nulls}/{total}")
        finally:
            app.dispose()

        rep.check("لا جداول ناقصة (بحساب المالك)", missing_tables(admin) == [])

        # 2) سجل التدقيق وسلسلة HMAC: لم يُضف ولم يتغير أي سطر
        r = verify_chain(admin, sec.hmac_key.encode("utf-8"))
        rep.check("سلسلة HMAC سليمة", r.ok, audit_summary(r))
        rep.check("سجل التدقيق لم يتغير", r.count == before["audit_count"] and r.last_hash == before["last_hash"],
                  f"count {before['audit_count']}→{r.count}, last_hash {'مطابقة' if r.last_hash == before['last_hash'] else 'مختلفة'}")

        # 3) كل البيانات السابقة كما هي (بصمة كل جدول، دون العمود الجديد)
        now = table_fingerprints(admin)
        changed = sorted(t for t, v in before["tables"].items() if now.get(t) != v)
        rep.check("محتوى كل الجداول السابقة لم يتغير", not changed,
                  f"{len(before['tables'])} جدولًا مطابقًا" if not changed else "تغيّر: " + ", ".join(changed))
        added = sorted(set(now) - set(before["tables"]))
        rep.check("الجداول المضافة هي المتوقعة فقط", set(added) <= set(NEW_TABLES), ", ".join(added) or "—")

        # 4) المشغّلات الجديدة موجودة
        with admin.connect() as c:
            have = {x[0] for x in c.execute(text(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname = ANY(:n)"), {"n": list(NEW_TRIGGERS)})}
        rep.check("مشغّلات الحماية الجديدة موجودة", have == set(NEW_TRIGGERS),
                  ", ".join(sorted(set(NEW_TRIGGERS) - have)) or "كلها موجودة")

        # 5) الصلاحيات: مطابقة تمامًا لـ APP_GRANTS
        after = role_grants(admin, sec.app_user)
        want = expected_grants(admin, APP_GRANTS)
        diff_missing, diff_extra = sorted(set(want) - set(after)), sorted(set(after) - set(want))
        rep.check("صلاحيات حساب التطبيق مطابقة لـ APP_GRANTS", not diff_missing and not diff_extra,
                  "مطابقة" if not (diff_missing or diff_extra)
                  else f"ناقص: {diff_missing[:10]} زائد: {diff_extra[:10]}")
        gained = sorted(set(after) - set(before["grants_before"]))
        lost = sorted(set(before["grants_before"]) - set(after))
        rep.note("صلاحيات أُضيفت: " + (", ".join(gained) or "لا شيء"))
        rep.note("صلاحيات أُزيلت: " + (", ".join(lost) or "لا شيء"))
    except Exception as e:  # noqa: BLE001
        rep.check("التحقق بعد التحديث", False, f"{type(e).__name__}: {sec.clean(e)}")
    finally:
        admin.dispose()

    if rep.failed:
        rep.note("**لا تعيدي تشغيل تطبيق المعاينة.** نقطة الاستعادة: فرع النسخة الاحتياطية المذكور في ملخص مهمة backup.")
    else:
        rep.note("كل الفحوص ناجحة. الخطوة التالية: Reboot app لتطبيق المعاينة في Streamlit.")
    return rep.finish()


if __name__ == "__main__":
    sys.exit(main())
