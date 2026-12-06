"""أدوات مشتركة لقاعدة المعاينة الجديدة healthcare-preview-v2 (سلسلة تدقيق جديدة بالمفتاح K).

المصدر: قاعدة healthcare-preview الحالية (أسرار PREVIEW_*). تُقرأ فقط، بمعاملات READ ONLY، ولا يُكتب فيها شيء.
الهدف: قاعدة «healthcare» الفارغة في فرع healthcare-preview-v2 (أسرار PREVIEW_V2_*).

لا يُطبع: عنوان أو مضيف أو كلمة سر أو مفتاح أو بصمة مفتاح أو password_hash أو أي قيمة توقيع.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re

from common import ADMIN_USER, ROLE_RE, Abort, Report, load_secrets, short_fp

from sqlalchemy import text  # noqa: E402

from hc.audit import GENESIS_HASH, verify_chain  # noqa: E402
from hc.trial import TRIAL_PREFIX  # noqa: E402

SOURCE_BRANCH = "healthcare-preview"
V2_BRANCH = "healthcare-preview-v2"
V2_DATABASE = "healthcare"
SOURCE_PREFIX, V2_PREFIX = "PREVIEW_", "PREVIEW_V2_"
GENESIS_ACTION = "audit.chain_genesis"
IMPORT_ACTION = "admin.user_import"
KEY_FP_LABEL = b"hc-audit-key-fingerprint-v1"
MIN_KEY_LEN = 32

# أعمدة الحساب المنقولة كما هي (password_hash يُنسخ ولا يُطبع ولا يدخل السجل)
USER_COLS = ("username", "password_hash", "full_name", "role", "is_active", "credential_version",
             "deactivated_at")
# جداول العرض التي تُعاد بالسكربتات نفسها، وتُقارن بالمصدر (دون المعرّفات الزمنية واسم المنفّذ)
DEMO_TABLES = ("allergens", "medications", "frequencies", "medication_frequencies", "not_given_reasons",
               "policy_settings", "ruleset_versions", "rule_versions", "rule_conditions",
               "rule_resolution_requirements", "incomplete_rules")
# جداول يجب أن تبدأ فارغة في القاعدة الجديدة (لا يُنقل المريض ولا أي نشاط سريري أو تجريبي)
EMPTY_TABLES = ("patients", "patient_allergies", "prescriptions", "prescription_stops", "alerts",
                "alert_resolutions", "alert_resolution_items", "alert_acknowledgments", "pharmacist_reviews",
                "scheduled_doses", "administrations", "referrals", "referral_closures",
                "public_trial_accounts", "trial_spaces", "trial_space_revocations")


# ------------------------------------------------------------------ المفتاح K
def key_problems(raw: str) -> list[str]:
    """الصيغة الوحيدة المقبولة: القيمة نفسها التي يقرؤها Streamlit من TOML، بلا علامات تنصيص ولا مسافات.
    هذا الفرق (قيمة مع علامات تنصيص في سكربت، وبدونها في التطبيق) هو ما أنتج سلسلة بمفتاحين سابقًا."""
    out = []
    if len(raw) < MIN_KEY_LEN:
        out.append(f"أقصر من {MIN_KEY_LEN} حرفًا")
    if any(q in raw for q in ('"', "'")):
        out.append("فيه علامة تنصيص (احفظي القيمة في GitHub دونها؛ في Streamlit تُكتب بين علامتين)")
    if raw != raw.strip() or any(c in raw for c in " \t"):
        out.append("فيه مسافة أو Tab")
    if "\n" in raw or "\r" in raw:
        out.append("فيه نهاية سطر")
    if "﻿" in raw:
        out.append("فيه BOM")
    if any(ord(c) > 127 or ord(c) < 32 for c in raw):
        out.append("فيه أحرف غير ASCII أو أحرف تحكم")
    if "=" in raw and not re.fullmatch(r"[A-Za-z0-9+/_-]+=*", raw):
        out.append("يبدو سطر TOML كاملًا (KEY = ...) لا القيمة وحدها")
    return out


def key_fingerprint(key: str) -> str:
    """بصمة لا تكشف المفتاح: HMAC(K, نص ثابت). تُخزَّن داخل سجل البداية فقط، ولا تُطبع."""
    return hmac.new(key.encode("utf-8"), KEY_FP_LABEL, hashlib.sha256).hexdigest()


# ------------------------------------------------------------------ قراءة (READ ONLY)
def read_only(conn) -> None:
    conn.exec_driver_sql("SET TRANSACTION READ ONLY")


def source_engine(url: str):
    """اتصال بالمصدر لا يستطيع الكتابة أصلًا: كل جلسة تبدأ بـ default_transaction_read_only=on،
    إضافة إلى SET TRANSACTION READ ONLY في كل استعلام."""
    from sqlalchemy import event

    from hc.db import make_engine
    eng = make_engine(url)

    @event.listens_for(eng, "connect")
    def _ro(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        cur.close()
        dbapi_conn.commit()
    return eng


def public_tables(engine) -> list[str]:
    with engine.connect() as c:
        read_only(c)
        return [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1"))]


def source_users(engine) -> list[dict]:
    """حسابات الفريق في المصدر (دون حسابات التجربة العامة try.*)، مرتبة بالمعرّف."""
    cols = ", ".join(("id", "created_at") + USER_COLS)
    with engine.connect() as c:
        read_only(c)
        return [dict(r) for r in c.execute(text(
            f"SELECT {cols} FROM users WHERE username NOT LIKE :p ORDER BY id"),
            {"p": TRIAL_PREFIX.replace("_", r"\_") + "%"}).mappings()]


def users_digest(rows: list[dict]) -> str:
    """بصمة لمقارنة الحسابات بين القاعدتين في الذاكرة فقط (لا تُطبع: تشمل password_hash)."""
    body = sorted(json.dumps({k: (None if r[k] is None else str(r[k])) for k in USER_COLS}, sort_keys=True)
                  for r in rows)
    return hashlib.sha256("\n".join(body).encode("utf-8")).hexdigest()


def target_users(engine) -> list[dict]:
    with engine.connect() as c:
        read_only(c)
        return [dict(r) for r in c.execute(text(
            f"SELECT {', '.join(USER_COLS)} FROM users ORDER BY id")).mappings()]


def demo_content(engine) -> dict[str, list]:
    """عدد الأسطر وبصمة المحتوى لجداول العرض، دون الأعمدة الزمنية (…_at) واسم المنفّذ (operator).
    المعرّفات تبقى في المقارنة: التحميل بالترتيب نفسه على قاعدة فارغة يعطي المعرّفات نفسها، فتُقارن العلاقات أيضًا."""
    out: dict[str, list] = {}
    with engine.connect() as c:
        read_only(c)
        for t in DEMO_TABLES:
            cols = [r[0] for r in c.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=:t"),
                {"t": t})]
            if not cols:
                out[t] = [None, "غير موجود"]
                continue
            drop = [x for x in cols if x.endswith("_at") or x == "operator"]
            minus = "".join(f" - '{x}'" for x in drop)
            n, h = c.execute(text(
                f"SELECT count(*), coalesce(md5(string_agg(j, E'\\n' ORDER BY j)), '') FROM "
                f"(SELECT (to_jsonb(x){minus})::text AS j FROM public.\"{t}\" x) s")).one()
            out[t] = [int(n), h]
    return out


def fk_orphans(engine) -> list[str]:
    """لكل مفتاح أجنبي في public: عدد الأسطر التي تشير إلى سطر غير موجود (يجب أن يكون صفرًا)."""
    problems = []
    with engine.connect() as c:
        read_only(c)
        fks = c.execute(text(
            "SELECT con.conname, cl.relname, att.attname, fcl.relname, fatt.attname"
            " FROM pg_constraint con JOIN pg_class cl ON cl.oid=con.conrelid"
            " JOIN pg_class fcl ON fcl.oid=con.confrelid JOIN pg_namespace n ON n.oid=cl.relnamespace"
            " JOIN pg_attribute att ON att.attrelid=con.conrelid AND att.attnum=con.conkey[1]"
            " JOIN pg_attribute fatt ON fatt.attrelid=con.confrelid AND fatt.attnum=con.confkey[1]"
            " WHERE con.contype='f' AND n.nspname='public' AND array_length(con.conkey,1)=1")).all()
        for name, t, col, ft, fcol in fks:
            n = c.execute(text(
                f'SELECT count(*) FROM public."{t}" x WHERE x."{col}" IS NOT NULL AND NOT EXISTS '
                f'(SELECT 1 FROM public."{ft}" y WHERE y."{fcol}" = x."{col}")')).scalar_one()
            if n:
                problems.append(f"{t}.{col}→{ft}: {n}")
    return problems


def audit_actions(engine) -> list[dict]:
    with engine.connect() as c:
        read_only(c)
        return [dict(r) for r in c.execute(text(
            "SELECT seq, actor_type, action, outcome, prev_hash, details FROM audit_log ORDER BY seq")).mappings()]


def source_audit_state(engine) -> dict:
    """عدد سطور سلسلة المصدر وآخر بصمة فيها (للربط في سجل البداية). لا يُتحقق من توقيعها: مفاتيحها غير متاحة كلها."""
    with engine.connect() as c:
        read_only(c)
        n, last_seq = c.execute(text("SELECT count(*), coalesce(max(seq), 0) FROM audit_log")).one()
        last_hash = c.execute(text("SELECT entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1")).scalar_one_or_none()
    return {"count": int(n), "last_seq": int(last_seq), "last_hash": last_hash or GENESIS_HASH}


def chain_ok(engine, key: str):
    return verify_chain(engine, key.encode("utf-8"))


# ------------------------------------------------------------------ الأسرار
def load_both(rep: Report):
    """يعيد (المصدر، الهدف) أو None بعد تسجيل الفشل. كل رسائل الخطأ تُنقّى من أسرار القاعدتين."""
    try:
        src = load_secrets(SOURCE_PREFIX, "healthcare-preview")
        dst = load_secrets(V2_PREFIX, "healthcare-preview")
    except Abort as e:
        rep.check("الأسرار موجودة", False, str(e))
        return None
    src.merged(dst)
    dst.merged(src)
    rep.check("الأسرار موجودة", True, "أسرار المصدر (PREVIEW_*) والقاعدة الجديدة (PREVIEW_V2_*)؛ القيم لا تُعرض")
    return src, dst


def target_secret_checks(rep: Report, src, dst, expected_db: str) -> None:
    """فحوص لا تحتاج اتصالًا: العناوين والأدوار والمفتاح."""
    rep.check("حساب الإدارة في القاعدة الجديدة هو neondb_owner", dst.admin_user == ADMIN_USER, f"user={dst.admin_user}")
    app_ok = bool(ROLE_RE.match(dst.app_user)) and dst.app_user not in (dst.admin_user, ADMIN_USER)
    rep.check("حساب التطبيق مستقل عن المالك", app_ok, f"app_role={dst.app_user}")
    rep.check("عنوانا القاعدة الجديدة على المضيف نفسه", dst.host == dst.app_host, f"host_fp={dst.host_fp}")
    rep.check(f"عنوانا القاعدة الجديدة على القاعدة «{expected_db}»",
              dst.database == expected_db and dst.app_database == expected_db,
              f"db={dst.database}/{dst.app_database}")
    rep.check("عنوان الإدارة اتصال مباشر (بلا -pooler)", "-pooler" not in dst.host)
    rep.check("القاعدة الجديدة على حوسبة غير حوسبة المصدر", dst.host != src.host,
              f"host_fp {src.host_fp} ≠ {dst.host_fp}")
    rep.check("القاعدة الجديدة ليست قاعدة المصدر", (dst.host, dst.database) != (src.host, src.database))
    rep.check("كلمة سر حساب التطبيق في الفرع الجديد غُيّرت (تختلف عن المصدر)",
              dst.app_password != src.app_password and dst.app_password != dst.admin_password,
              "مختلفة" if dst.app_password != src.app_password else "مطابقة لكلمة سر المصدر: غيّريها في Neon أولًا")
    probs = key_problems(dst.hmac_key)
    rep.check("مفتاح K بالصيغة الوحيدة المقبولة (القيمة وحدها)", not probs,
              f"الطول {len(dst.hmac_key)}" if not probs else "؛ ".join(probs))


def hc_env_for(dst) -> dict:
    return {"HC_ENV": "demo", "HC_DISPLAY_TZ": "Asia/Aden", "HC_DEMO_DATABASE_URL": dst.app_url,
            "HC_DEMO_ADMIN_DATABASE_URL": dst.admin_url, "HC_DEMO_AUDIT_HMAC_KEY": dst.hmac_key,
            "HC_DEMO_ALLOW_ILLUSTRATIVE_RULES": "true"}


def env_int(name: str) -> int:
    v = (os.environ.get(name) or "").strip()
    if not v.isdigit():
        raise Abort(f"المتغير {name} مطلوب (رقم)")
    return int(v)


__all__ = ["short_fp"]


# ------------------------------------------------------------------ القاعدة الموروثة في الفرع v2
def lock_inherited_db(owner_url: str, app_url: str, app_role: str, dbname: str) -> list[str]:
    """يمنع حساب التطبيق من نسخة القاعدة القديمة التي يرثها الفرع v2 (neondb). يُشغَّل على حوسبة v2 وحدها.

    REVOKE على مستوى القاعدة (CONNECT و TEMPORARY من PUBLIC، وكل الصلاحيات من حساب التطبيق). لا يمس أي
    سطر أو جدول، ولا الفرع الأصلي (فرع Neon نسخة مستقلة). يعيد قائمة المشكلات (فارغة = مقفلة ومثبتة).
    """
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from hc.db import normalize_url
    if not ROLE_RE.match(app_role) or app_role == ADMIN_USER or not re.fullmatch(r"[A-Za-z0-9_]+", dbname):
        return ["اسم حساب التطبيق أو القاعدة غير صالح"]
    problems: list[str] = []
    eng = create_engine(normalize_url(owner_url), isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            me, db = c.execute(text("SELECT current_user, current_database()")).one()
            if me != ADMIN_USER or db != dbname:
                return [f"اتصال غير متوقع: user={me}, db={db}"]
            c.exec_driver_sql(f'REVOKE CONNECT, TEMPORARY ON DATABASE "{dbname}" FROM PUBLIC')
            c.exec_driver_sql(f'REVOKE ALL ON DATABASE "{dbname}" FROM "{app_role}"')
            can = c.execute(text("SELECT has_database_privilege(:r, :d, 'CONNECT')"),
                            {"r": app_role, "d": dbname}).scalar_one()
            sessions = c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname=:d AND usename=:r"),
                                 {"d": dbname, "r": app_role}).scalar_one()
            if can:
                problems.append(f"{app_role} ما زال يملك CONNECT على {dbname} (عبر دور آخر؟)")
            if sessions:
                problems.append(f"جلسات مفتوحة لـ {app_role} على {dbname}: {sessions}")
    finally:
        eng.dispose()
    # إثبات عملي: دخول حساب التطبيق إلى القاعدة الموروثة يجب أن يُرفض
    u = make_url(normalize_url(app_url)).set(database=dbname)
    probe = create_engine(u, connect_args={"connect_timeout": 10})
    try:
        with probe.connect():
            problems.append(f"{app_role} استطاع الدخول إلى {dbname}")
    except Exception as e:  # noqa: BLE001
        if "permission denied for database" not in str(e):
            problems.append(f"محاولة دخول {app_role} فشلت لسبب آخر ({type(e).__name__}): لم يُثبت المنع")
    finally:
        probe.dispose()
    return problems


def inherited_db_problems(engine, app_role: str, keep_db: str) -> list[str]:
    """قراءة فقط: القواعد التي يملكها المالك في الحوسبة نفسها (غير قاعدة keep_db) ويستطيع حساب التطبيق دخولها."""
    with engine.connect() as c:
        read_only(c)
        rows = c.execute(text(
            "SELECT datname, has_database_privilege(:r, datname, 'CONNECT') FROM pg_database"
            " WHERE NOT datistemplate AND datname <> :k AND pg_get_userbyid(datdba) = current_user"),
            {"r": app_role, "k": keep_db}).all()
    return sorted(d for d, can in rows if can)
