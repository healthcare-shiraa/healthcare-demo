"""أدوات مشتركة لتحديث مخطط قاعدة healthcare-preview عبر GitHub Actions.

قواعد ثابتة في كل الملفات:
- لا يُطبع أي سر: لا عنوان اتصال ولا كلمة سر ولا اسم مضيف ولا مفتاح. تُخفى أجزاء العناوين في سجل GitHub
  (::add-mask::) قبل أي اتصال، وتُنقّى رسائل الأخطاء قبل طباعتها.
- لا كتابة في القاعدة من هذه الأدوات: كل الاستعلامات هنا قراءة فقط. الكتابة الوحيدة هي scripts/init_db.py
  في خطوة منفصلة بعد الموافقة اليدوية.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import Engine, make_url  # noqa: E402

ADMIN_USER = "neondb_owner"
EXPECTED_DB_ENV = "demo"
NEW_TABLES = ("public_trial_accounts", "trial_spaces", "trial_space_revocations")
UPGRADE_ITEMS = frozenset(NEW_TABLES + ("patients.space_id",))
NEW_TRIGGERS = ("public_trial_accounts_append_only", "trial_spaces_append_only",
                "trial_space_revocations_append_only", "patients_space_immutable")
ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
SECRET_NAMES = ("PREVIEW_ADMIN_DATABASE_URL", "PREVIEW_APP_DATABASE_URL", "PREVIEW_AUDIT_HMAC_KEY")
IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"


class Abort(Exception):
    """فشل شرط إلزامي. الرسالة آمنة للطباعة (لا تحتوي أسرارًا)."""


def short_fp(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def mask(value: str | None) -> None:
    if value and IN_ACTIONS:
        print(f"::add-mask::{value}", flush=True)


# ------------------------------------------------------------------ الأسرار
@dataclass
class Secrets:
    admin_url: str = field(repr=False)
    app_url: str = field(repr=False)
    hmac_key: str = field(repr=False)
    admin_user: str
    app_user: str
    host: str = field(repr=False)
    app_host: str = field(repr=False)
    database: str
    app_database: str
    admin_password: str = field(default="", repr=False)
    app_password: str = field(default="", repr=False)
    _redact: tuple = field(default=(), repr=False)

    @property
    def host_fp(self) -> str:
        return short_fp(self.host)

    def merged(self, other: "Secrets") -> "Secrets":
        """يضيف أجزاء أسرار أخرى إلى ما يُنقّى من الرسائل (عند استعمال قاعدتين في سكربت واحد)."""
        self._redact = tuple(self._redact) + tuple(other._redact)
        return self

    @property
    def is_local(self) -> bool:
        return self.host in LOCAL_HOSTS and self.app_host in LOCAL_HOSTS

    def clean(self, msg: object) -> str:
        """يزيل أي جزء سري من نص قبل طباعته."""
        s = str(msg)
        for part in sorted(self._redact, key=len, reverse=True):
            if part:
                s = s.replace(part, "***")
        s = re.sub(r"ep-[a-z0-9-]+", "ep-***", s)
        return s.splitlines()[0][:300] if s else s


def _normalize(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def load_secrets(prefix: str = "PREVIEW_", env_label: str = "healthcare-preview") -> Secrets:
    """prefix: PREVIEW_ لقاعدة المعاينة الحالية (المصدر)، PREVIEW_V2_ للقاعدة الجديدة."""
    names = (f"{prefix}ADMIN_DATABASE_URL", f"{prefix}APP_DATABASE_URL", f"{prefix}AUDIT_HMAC_KEY")
    missing = [n for n in names if not (os.environ.get(n) or "").strip()]
    if missing:
        raise Abort(f"أسرار غير موجودة في بيئة GitHub «{env_label}»: " + ", ".join(missing))
    admin_raw = _normalize(os.environ[names[0]])
    app_raw = _normalize(os.environ[names[1]])
    key = os.environ[names[2]]
    parsed = []
    for name, raw in ((names[0], admin_raw), (names[1], app_raw)):
        mask(raw)
        try:
            u = make_url(raw)
        except Exception:  # noqa: BLE001
            raise Abort(f"{name}: ليس عنوان اتصال PostgreSQL صالحًا") from None
        if not u.drivername.startswith("postgresql"):
            raise Abort(f"{name}: يجب أن يبدأ بـ postgresql://")
        if not (u.host and u.username and u.password and u.database):
            raise Abort(f"{name}: ينقصه المضيف أو اسم المستخدم أو كلمة السر أو اسم القاعدة")
        mask(u.password)
        mask(u.host)
        mask(u.host.split(".")[0])  # معرّف الحوسبة ep-…
        parsed.append(u)
    a, p = parsed
    mask(key)
    redact = (admin_raw, app_raw, a.password, p.password, a.host, p.host,
              a.host.split(".")[0], p.host.split(".")[0], key, os.environ.get("NEON_API_KEY", ""))
    return Secrets(admin_url=admin_raw, app_url=app_raw, hmac_key=key, admin_user=a.username,
                   app_user=p.username, host=a.host, app_host=p.host, database=a.database,
                   app_database=p.database, admin_password=a.password, app_password=p.password,
                   _redact=redact)


def hc_source(sec: Secrets) -> dict:
    """المتغيرات التي تقرؤها أدوات المشروع (hc/config.py) لبيئة demo."""
    return {"HC_ENV": "demo", "HC_DISPLAY_TZ": "Asia/Aden",
            "HC_DEMO_DATABASE_URL": sec.app_url, "HC_DEMO_ADMIN_DATABASE_URL": sec.admin_url,
            "HC_DEMO_AUDIT_HMAC_KEY": sec.hmac_key}


# ------------------------------------------------------------------ التقرير
class Report:
    def __init__(self, title: str):
        self.title = title
        self.rows: list[tuple[str, str, str]] = []
        self.notes: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append(("✅" if ok else "❌", name, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    def warn(self, name: str, detail: str) -> None:
        self.rows.append(("⚠️", name, detail))
        print(f"[WARN] {name} — {detail}", flush=True)

    def note(self, text_: str) -> None:
        self.notes.append(text_)
        print(text_, flush=True)

    @property
    def failed(self) -> list[str]:
        return [r[1] for r in self.rows if r[0] == "❌"]

    def write_summary(self) -> None:
        lines = [f"## {self.title}", "", "| | الفحص | التفاصيل |", "|---|---|---|"]
        lines += [f"| {s} | {n} | {d.replace('|', '/')} |" for s, n, d in self.rows]
        if self.notes:
            lines += [""] + self.notes
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n\n")

    def finish(self) -> int:
        self.write_summary()
        if self.failed:
            print(f"\nتوقف: {len(self.failed)} شرط/شروط لم تتحقق: " + "؛ ".join(self.failed), flush=True)
            return 1
        return 0


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


# ------------------------------------------------------------------ لقطة القاعدة (قراءة فقط)
def _q(conn, name: str) -> str:
    return conn.dialect.identifier_preparer.quote(name)


def table_fingerprints(engine: Engine) -> dict[str, list]:
    """عدد الأسطر وبصمة المحتوى لكل جدول. يُستثنى العمود الجديد space_id فتبقى البصمة ثابتة بعد إضافته."""
    out: dict[str, list] = {}
    with engine.connect() as c:
        c.exec_driver_sql("SET TRANSACTION READ ONLY")
        names = [r[0] for r in c.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1"))]
        for t in names:
            n, h = c.execute(text(
                f"SELECT count(*), coalesce(md5(string_agg(j, E'\\n' ORDER BY j)), '') FROM "
                f"(SELECT (to_jsonb(x) - 'space_id')::text AS j FROM public.{_q(c, t)} x) s")).one()
            out[t] = [int(n), h]
    return out


def role_grants(engine: Engine, role: str) -> list[str]:
    """صلاحيات دور على الجداول والتسلسلات والأعمدة في public، كما هي مخزنة فعليًا."""
    with engine.connect() as c:
        c.exec_driver_sql("SET TRANSACTION READ ONLY")
        rel = c.execute(text(
            "SELECT c.relname, x.privilege_type FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,"
            " aclexplode(c.relacl) x WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f')"
            " AND x.grantee=(SELECT oid FROM pg_roles WHERE rolname=:r)"), {"r": role}).all()
        col = c.execute(text(
            "SELECT c.relname, a.attname, x.privilege_type FROM pg_attribute a"
            " JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace,"
            " aclexplode(a.attacl) x WHERE n.nspname='public' AND a.attnum>0 AND NOT a.attisdropped"
            " AND x.grantee=(SELECT oid FROM pg_roles WHERE rolname=:r)"), {"r": role}).all()
    return sorted({f"{t}:{p}" for t, p in rel} | {f"{t}.{a}:{p}" for t, a, p in col})


def expected_grants(engine: Engine, grants_map: dict[str, str]) -> list[str]:
    """ما يجب أن يملكه حساب التطبيق بعد init_db، مشتقًا من APP_GRANTS في hc/schema.py نفسه."""
    out: set[str] = set()
    for table, spec in grants_map.items():
        for part in re.findall(r"[A-Z]+(?:\s*\([^)]*\))?", spec):
            m = re.fullmatch(r"([A-Z]+)\s*(?:\(([^)]*)\))?", part.strip())
            priv, cols = m.group(1), m.group(2)
            if cols:
                out |= {f"{table}.{col.strip()}:{priv}" for col in cols.split(",")}
            else:
                out.add(f"{table}:{priv}")
    with engine.connect() as c:
        seqs = [r[0] for r in c.execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace"
            " WHERE n.nspname='public' AND c.relkind='S'"))]
    out |= {f"{s}:USAGE" for s in seqs}
    return sorted(out)


def ownership_problems(engine: Engine) -> list[str]:
    with engine.connect() as c:
        rows = c.execute(text(
            "SELECT 'table '||c.relname, pg_get_userbyid(c.relowner) FROM pg_class c"
            " JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','S','v','m')"
            " UNION ALL SELECT 'function '||p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p"
            " JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'")).all()
        me = c.execute(text("SELECT current_user")).scalar_one()
    return sorted(f"{obj} (owner={owner})" for obj, owner in rows if owner != me)


def audit_summary(report) -> str:
    probs = list(report.problems)
    content = sum("البصمة لا تطابق المحتوى" in p for p in probs)
    link = sum("بصمة السطر السابق" in p for p in probs)
    gaps = sum("فجوة" in p for p in probs)
    hint = ""
    if probs and content == report.count and link == 0 and gaps == 0:
        hint = " — كل الأسطر لا تطابق والروابط سليمة: الأرجح أن المفتاح ليس مفتاح هذه السلسلة"
    elif probs:
        hint = " — مشكلات جزئية: احتمال تلف أو تعديل؛ لا تكملي"
    return (f"ok={report.ok} count={report.count} last_seq={report.last_seq}"
            f" problems={len(probs)} (content={content}, link={link}, gaps={gaps}){hint}")


def dump_state(state: dict) -> str:
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
