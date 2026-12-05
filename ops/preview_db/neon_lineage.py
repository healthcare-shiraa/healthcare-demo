"""مصدر بيانات healthcare-preview: نسب الفرع في Neon وخط زمني لسجل التدقيق. قراءة فقط.

Neon API (GET فقط): فرع المعاينة (parent_id و parent_timestamp و parent_lsn و created_at و last_reset_at ...)،
والفرع الأب، وكل فروع المشروع، والمشاريع الأخرى التي يراها المفتاح، وعمليات Neon على فرع المعاينة.
القاعدة (معاملة READ ONLY): لكل مقطع متصل من السجلات بنفس نوع الكاتب: النطاق وأول/آخر وقت والإجراءات.
لا يُطبع: مفتاح أو عنوان اتصال أو مضيف أو حقل details أو أسماء المستخدمين (يُطبع فقط هل الحساب تجريبي try.*).
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from collections import Counter
from itertools import groupby

from common import Abort, Report, load_secrets

from sqlalchemy import text  # noqa: E402

from hc.db import make_engine  # noqa: E402
from neon import Neon, NeonHTTPError, project_id_hint  # noqa: E402

BRANCH_FIELDS = ("id", "name", "parent_id", "parent_timestamp", "parent_lsn", "created_at", "updated_at",
                 "last_reset_at", "default", "protected", "current_state", "init_source", "logical_size")


def _b(b: dict, names: dict) -> str:
    parts = [f"{k}={b.get(k)}" for k in BRANCH_FIELDS if b.get(k) not in (None, "")]
    if b.get("parent_id"):
        parts.append(f"parent_name={names.get(b['parent_id'], '؟ (غير موجود الآن)')}")
    return "، ".join(parts)


def main() -> int:
    rep = Report("مصدر بيانات healthcare-preview (Neon API + خط زمني للسجل، قراءة فقط)")
    exp_branch = os.environ.get("EXPECTED_NEON_BRANCH", "healthcare-preview")
    try:
        sec = load_secrets()
        neon = Neon(os.environ.get("NEON_API_KEY", ""))
        t = neon.locate(sec.host, project_id_hint())
    except Abort as e:
        rep.check("تحديد فرع المعاينة", False, str(e))
        return rep.finish()
    if not rep.check("الهدف فرع المعاينة وليس الافتراضي", t.branch_name == exp_branch and not t.branch_default,
                     f"branch={t.branch_name}"):
        return rep.finish()

    # ---------------------------------------------------------------- Neon: المشروع وفروعه
    try:
        proj = neon.req("GET", f"/projects/{t.project_id}").get("project", {})
        rep.note(f"\n**المشروع:** name={proj.get('name')}، id={t.project_id}، created_at={proj.get('created_at')}، "
                 f"region={proj.get('region_id')}، pg_version={proj.get('pg_version')}")
        branches = neon.req("GET", f"/projects/{t.project_id}/branches").get("branches", [])
    except Abort as e:
        rep.check("قراءة فروع المشروع", False, sec.clean(e))
        return rep.finish()
    names = {b["id"]: b.get("name") for b in branches}
    prev = next((b for b in branches if b["id"] == t.branch_id), None) or neon.branch(t.project_id, t.branch_id)
    rep.note(f"\n**1–3) فرع المعاينة:** {_b(prev, names)}")
    parent = next((b for b in branches if b["id"] == prev.get("parent_id")), None)
    if parent:
        rep.note(f"**الفرع الأب:** {_b(parent, names)}")
    elif prev.get("parent_id"):
        rep.note("**الفرع الأب:** غير موجود في المشروع الآن (حُذف؟) — parent_id مذكور أعلاه")
    else:
        rep.note("**الفرع الأب:** لا يوجد (فرع جذري)")

    rep.note("\n**4) كل فروع المشروع:**")
    for b in sorted(branches, key=lambda x: x.get("created_at") or ""):
        mark = " ← المعاينة" if b["id"] == t.branch_id else (" ← الأب" if parent and b["id"] == parent["id"] else "")
        rep.note(f"- {_b(b, names)}{mark}")

    try:
        eps = neon.req("GET", f"/projects/{t.project_id}/endpoints").get("endpoints", [])
        rep.note("\n**الحوسبات (بلا أسماء مضيفين):** " + "؛ ".join(
            f"branch={names.get(e.get('branch_id'), e.get('branch_id'))} type={e.get('type')} "
            f"created_at={e.get('created_at')} last_active={e.get('last_active')}" for e in eps))
    except Abort:
        pass

    try:
        ops = neon.req("GET", f"/projects/{t.project_id}/operations?limit=100").get("operations", [])
        mine = [o for o in ops if o.get("branch_id") in (t.branch_id, prev.get("parent_id"))]
        rep.note("\n**عمليات Neon على فرع المعاينة وأبيه (آخر 100 عملية في المشروع):**")
        for o in sorted(mine, key=lambda o: o.get("created_at") or ""):
            rep.note(f"- {o.get('created_at')} {o.get('action')} ({o.get('status')}) على "
                     f"{names.get(o.get('branch_id'), o.get('branch_id'))}")
        if not mine:
            rep.note("- لا شيء في آخر 100 عملية")
    except Abort as e:
        rep.note(f"- تعذرت قراءة العمليات: {sec.clean(e)}")

    # مشاريع أخرى يراها المفتاح (أسماء وتواريخ فقط)
    others = []
    for path in ("/projects?limit=400",):
        try:
            others += neon.req("GET", path).get("projects", [])
        except NeonHTTPError:
            pass
    try:
        for o in neon.req("GET", "/users/me/organizations").get("organizations", []):
            q = urllib.parse.urlencode({"limit": 400, "org_id": o["id"]})
            others += neon.req("GET", f"/projects?{q}").get("projects", [])
    except NeonHTTPError:
        pass
    seen = {t.project_id}
    rows_o = [p for p in others if p["id"] not in seen and not seen.add(p["id"])]
    rep.note("\n**مشاريع Neon أخرى يراها المفتاح:** " + ("؛ ".join(
        f"{p.get('name')} (id={p['id']}, created_at={p.get('created_at')})" for p in rows_o) or "لا شيء"))

    # ---------------------------------------------------------------- القاعدة: خط زمني (قراءة فقط)
    eng = make_engine(sec.admin_url)
    try:
        with eng.connect() as c:
            c.exec_driver_sql("SET TRANSACTION READ ONLY")
            rows = [dict(r) for r in c.execute(text(
                "SELECT seq, occurred_at, actor_type, actor_role, action, outcome,"
                " coalesce(actor_username LIKE 'try.%', false) AS trial FROM audit_log ORDER BY seq")).mappings()]
            pat = c.execute(text("SELECT min(created_at), max(created_at), count(*) FROM patients")).one()
            usr = c.execute(text("SELECT count(*), min(created_at), max(created_at),"
                                 " count(*) FILTER (WHERE username LIKE 'try.%') FROM users")).one()
            mrn = c.execute(text("SELECT value FROM counters WHERE name='patient_mrn'")).scalar_one_or_none()
            rules = c.execute(text("SELECT count(*), min(created_at), max(created_at) FROM ruleset_versions")).one() \
                if _has(c, "ruleset_versions", "created_at") else None
    except Exception as e:  # noqa: BLE001
        rep.check("قراءة الخط الزمني", False, f"{type(e).__name__}: {sec.clean(e)}")
        return rep.finish()
    finally:
        eng.dispose()

    rep.note(f"\n**البيانات:** users={usr[0]} (تجريبية try.*={usr[3]}, من {usr[1]} إلى {usr[2]})؛ "
             f"patients={pat[2]} (من {pat[0]} إلى {pat[1]})؛ عداد MRN={mrn}"
             + (f"؛ إصدارات القواعد={rules[0]} ({rules[1]} → {rules[2]})" if rules else ""))
    rep.note(f"**سجل التدقيق:** {len(rows)} سطرًا، من {rows[0]['occurred_at'] if rows else '—'} "
             f"إلى {rows[-1]['occurred_at'] if rows else '—'}")
    rep.note("\n| النطاق | نوع الكاتب | الأدوار | حساب تجريبي | من | إلى | الإجراءات (العدد) | النتائج |")
    rep.note("|---|---|---|---|---|---|---|---|")
    for actor, grp in groupby(rows, key=lambda r: r["actor_type"]):
        g = list(grp)
        roles = Counter(r["actor_role"] or "—" for r in g)
        acts = Counter(r["action"] for r in g)
        outs = Counter(r["outcome"] for r in g)
        rep.note(f"| {g[0]['seq']}–{g[-1]['seq']} | {actor} | {_c(roles)} | {sum(r['trial'] for r in g)} | "
                 f"{g[0]['occurred_at']} | {g[-1]['occurred_at']} | {_c(acts)} | {_c(outs)} |")
    rep.write_summary()
    return 0


def _c(c: Counter) -> str:
    return ", ".join(f"{k}={v}" for k, v in c.most_common())


def _has(conn, table: str, col: str) -> bool:
    return bool(conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name=:t AND column_name=:c"),
                             {"t": table, "c": col}).first())


if __name__ == "__main__":
    sys.exit(main())
