"""لوحة المؤشرات، وسجل التنبيهات والقرارات، وعرض سجل التدقيق، والقواعد الفعّالة — للقراءة فقط.

أُضيفت بعد مقارنة الميزات مع النموذج التجريبي health-care.zip (لوحة التحكم والتقارير وسجل التدقيق
وصفحة الإعدادات)، وأُعيد تنفيذها هنا بما يتوافق مع قواعد هذا التطبيق:

- كل دالة تمر بـ read_as: تتحقق من الجلسة والدور، وتُسجَّل القراءة المرفوضة في السجل.
- كل رقم أو سطر مقيّد بنطاق المستخدم (scope.clause): الزائر يرى مساحته فقط، وحساب الفريق يرى
  بيانات الفريق فقط. في النموذج المرجعي كان سجل التدقيق والتقارير تُقرأ من الجدول كله دون حصر؛
  لم يُنقل ذلك.
- موظف التسجيل يرى ما يخص المرضى فقط، لأنه لا يقرأ الوصفات في هذا التطبيق.
- لا كتابة في قاعدة البيانات، ولا محرك قواعد ثانٍ: القواعد تُقرأ من جداولها كما حمّلها المالك.
"""
from __future__ import annotations

import json

from sqlalchemy import text

from . import prescriptions as RX
from . import scope
from .access import CLINICAL, read_as
from .audit import Ctx, verify_chain
from .auth import ALL_ROLES, Session
from .reference import get_policies
from .rules import active_ruleset_id, ruleset_kind_of

AUDIT_LIMIT_MAX = 500
# محاولة وصول من مساحة أخرى تُسجَّل على معرّف الكيان المستهدف (scope.OutOfScope). هذه الأسطر نشاط الزائر الآخر،
# فلا تظهر للزائر صاحب الكيان، ولا تُحسب ضمن محاولات التوثيق الممنوعة.
OUT_OF_SCOPE_LIKE = '%"code":"out_of_scope"%'


def _scalar(conn, sql: str, params: dict) -> int:
    return int(conn.execute(text(sql), params).scalar_one() or 0)


def _grouped(conn, sql: str, params: dict) -> dict[str, int]:
    return {str(r[0]): int(r[1]) for r in conn.execute(text(sql), params)}


def _alerts_query(cond: str) -> str:
    return (
        "SELECT a.id, a.prescription_id, a.severity, a.alert_text, a.created_at,"
        " rv.code, rv.rule_type, rv.resolution_policy, rv.existing_rx_policy,"
        " rx.status AS rx_status, p.mrn, p.full_name AS patient_name, m.name AS medication,"
        " orx_m.name AS related_medication, al.name AS allergen_name,"
        " rr.id AS resolution_id, rr.note AS resolution_note, rr.created_at AS resolved_at,"
        " ru.full_name AS resolved_by, ak.created_at AS acknowledged_at, au.full_name AS acknowledged_by"
        " FROM alerts a"
        " JOIN rule_versions rv ON rv.id = a.rule_version_id"
        " JOIN prescriptions rx ON rx.id = a.prescription_id"
        " JOIN patients p ON p.id = rx.patient_id"
        " JOIN medications m ON m.id = rx.medication_id"
        " LEFT JOIN patient_allergies pa ON pa.id = a.related_allergy_id"
        " LEFT JOIN allergens al ON al.id = pa.allergen_id"
        " LEFT JOIN prescriptions orx ON orx.id = a.related_prescription_id"
        " LEFT JOIN medications orx_m ON orx_m.id = orx.medication_id"
        " LEFT JOIN alert_resolutions rr ON rr.alert_id = a.id"
        " LEFT JOIN users ru ON ru.id = rr.pharmacist_id"
        " LEFT JOIN alert_acknowledgments ak ON ak.alert_id = a.id"
        " LEFT JOIN users au ON au.id = ak.pharmacist_id"
        " WHERE " + cond + " ORDER BY a.id DESC"
    )


def _alert_rows(conn, user: dict) -> list[dict]:
    cond, params = scope.clause(user, "p")
    out = []
    for r in conn.execute(text(_alerts_query(cond)), params).mappings():
        d = dict(r)
        d["state"] = RX.alert_state(d)
        out.append(d)
    return out


# ---------------------------------------------------------------- لوحة المؤشرات والتقارير

def dashboard(ctx: Ctx, session: Session) -> dict:
    """أرقام مجمّعة داخل نطاق المستخدم. موظف التسجيل يحصل على قسم المرضى فقط."""
    def fn(conn, user):
        cond, params = scope.clause(user, "p")
        out: dict = {"role": user["role"]}
        out["patients"] = {
            "total": _scalar(conn, "SELECT count(*) FROM patients p WHERE " + cond, params),
            "allergy_status": _grouped(conn, "SELECT p.allergy_status, count(*) FROM patients p WHERE " + cond
                                       + " GROUP BY p.allergy_status", params),
        }
        if user["role"] not in CLINICAL:
            return out

        rx_join = " FROM prescriptions rx JOIN patients p ON p.id = rx.patient_id WHERE " + cond
        out["prescriptions"] = {"by_status": _grouped(conn, "SELECT rx.status, count(*)" + rx_join
                                                      + " GROUP BY rx.status", params)}
        out["prescriptions"]["total"] = sum(out["prescriptions"]["by_status"].values())

        alerts = _alert_rows(conn, user)
        by_state: dict[str, int] = {}
        by_rule: dict[str, dict[str, int]] = {}
        for a in alerts:
            by_state[a["state"]] = by_state.get(a["state"], 0) + 1
            rule = by_rule.setdefault(a["code"], {"total": 0, "critical": 0})
            rule["total"] += 1
            rule["critical"] += a["severity"] == "critical"
        out["alerts"] = {
            "total": len(alerts),
            "critical": sum(a["severity"] == "critical" for a in alerts),
            "by_state": by_state,
            "by_rule": by_rule,
        }

        adm_join = (" FROM administrations ad JOIN scheduled_doses d ON d.id = ad.scheduled_dose_id"
                    " JOIN prescriptions rx ON rx.id = d.prescription_id JOIN patients p ON p.id = rx.patient_id"
                    " WHERE " + cond)
        out["administrations"] = {"by_outcome": _grouped(conn, "SELECT ad.outcome, count(*)" + adm_join
                                                         + " GROUP BY ad.outcome", params)}
        out["administrations"]["total"] = sum(out["administrations"]["by_outcome"].values())

        ref_sql = ("SELECT count(*) FROM referrals rf JOIN administrations ad ON ad.id = rf.administration_id"
                   " JOIN scheduled_doses d ON d.id = ad.scheduled_dose_id"
                   " JOIN prescriptions rx ON rx.id = d.prescription_id JOIN patients p ON p.id = rx.patient_id"
                   " LEFT JOIN referral_closures rc ON rc.referral_id = rf.id WHERE rc.id IS NULL AND " + cond)
        ref_params = dict(params)
        if user["role"] == "doctor":  # مثل list_referrals: الطبيب يرى إحالات وصفاته فقط
            ref_sql += " AND rx.prescriber_id = :_me"
            ref_params["_me"] = user["id"]
        out["open_referrals"] = _scalar(conn, ref_sql, ref_params)

        # محاولات توثيق «أُعطيت» التي منعها النظام، من سجل التدقيق، لجرعات داخل النطاق فقط
        out["blocked_documentation"] = _scalar(conn, (
            "SELECT count(*) FROM audit_log al WHERE al.action = 'dose.document' AND al.outcome = 'denied'"
            " AND al.details NOT LIKE :_oos AND al.entity_type = 'dose' AND al.entity_id IN ("
            "SELECT CAST(d.id AS TEXT) FROM scheduled_doses d JOIN prescriptions rx ON rx.id = d.prescription_id"
            " JOIN patients p ON p.id = rx.patient_id WHERE " + cond + ")"), {**params, "_oos": OUT_OF_SCOPE_LIKE})
        return out

    return read_as(ctx, session, ALL_ROLES, fn, "insights.dashboard")


# ---------------------------------------------------------------- سجل التنبيهات والقرارات

def alerts_log(ctx: Ctx, session: Session) -> list[dict]:
    """كل التنبيهات داخل النطاق مع حالتها ومن سوّاها أو أقرّ بها ومتى (للأدوار السريرية)."""
    return read_as(ctx, session, CLINICAL, _alert_rows, "insights.alerts")


# ---------------------------------------------------------------- سجل التدقيق (مقيّد بالنطاق)

def _scoped_entities(user: dict) -> tuple[str, dict]:
    """شرط على audit_log: السطر يخص كيانًا (مريضًا أو وصفة أو تنبيهًا أو جرعة أو إحالة) داخل نطاق المستخدم.
    أسطر الدخول والإدارة وغيرها مما لا يرتبط بمريض لا تظهر، لأن الحسابات التجريبية مشتركة بين الزوار."""
    cond, params = scope.clause(user, "p")
    parts = ["(al.entity_type = 'patient' AND al.entity_id IN (SELECT CAST(p.id AS TEXT) FROM patients p WHERE "
             + cond + "))"]
    if user["role"] in CLINICAL:
        rx = " JOIN prescriptions rx ON rx.id = {t}.prescription_id JOIN patients p ON p.id = rx.patient_id"
        parts += [
            "(al.entity_type = 'prescription' AND al.entity_id IN (SELECT CAST(rx.id AS TEXT) FROM prescriptions rx"
            " JOIN patients p ON p.id = rx.patient_id WHERE " + cond + "))",
            "(al.entity_type = 'alert' AND al.entity_id IN (SELECT CAST(a.id AS TEXT) FROM alerts a"
            + rx.format(t="a") + " WHERE " + cond + "))",
            "(al.entity_type = 'dose' AND al.entity_id IN (SELECT CAST(d.id AS TEXT) FROM scheduled_doses d"
            + rx.format(t="d") + " WHERE " + cond + "))",
            "(al.entity_type = 'referral' AND al.entity_id IN (SELECT CAST(rf.id AS TEXT) FROM referrals rf"
            " JOIN administrations ad ON ad.id = rf.administration_id"
            " JOIN scheduled_doses d ON d.id = ad.scheduled_dose_id" + rx.format(t="d") + " WHERE " + cond + "))",
        ]
    return "(" + " OR ".join(parts) + ")", params


def audit_entries(ctx: Ctx, session: Session, *, limit: int = 200, outcome: str | None = None,
                  action: str | None = None) -> list[dict]:
    """أسطر سجل التدقيق الخاصة بكيانات داخل نطاق المستخدم، الأحدث أولًا. البصمات تُعرض مختصرة."""
    limit = max(1, min(int(limit), AUDIT_LIMIT_MAX))

    def fn(conn, user):
        cond, params = _scoped_entities(user)
        where = [cond]
        if user["space_id"] is not None:
            where.append("al.details NOT LIKE :_oos")
            params["_oos"] = OUT_OF_SCOPE_LIKE
        if outcome:
            where.append("al.outcome = :_o")
            params["_o"] = outcome
        if action:
            where.append("al.action = :_a")
            params["_a"] = action
        params["_lim"] = limit
        rows = conn.execute(text(
            "SELECT al.seq, al.occurred_at, al.actor_username, al.actor_role, al.action, al.entity_type,"
            " al.entity_id, al.outcome, al.details, al.entry_hash FROM audit_log al WHERE "
            + " AND ".join(where) + " ORDER BY al.seq DESC LIMIT :_lim"), params).mappings()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["details"] = json.loads(d["details"])
            except (TypeError, ValueError):
                pass
            d["entry_hash_short"] = d.pop("entry_hash")[:12]
            out.append(d)
        return out

    return read_as(ctx, session, ALL_ROLES, fn, "insights.audit")


def audit_integrity(ctx: Ctx, session: Session) -> dict:
    """تحقق تشفيري من سلسلة السجل كاملة (للقراءة فقط، لا يغيّر شيئًا).
    عدد الأسطر الكلي لا يُعرض للحسابات التجريبية لأن السجل يشمل الفريق والزوار الآخرين."""
    def fn(conn, user):
        return user

    user = read_as(ctx, session, ALL_ROLES, fn, "insights.audit_verify")
    rep = verify_chain(ctx.engine, ctx.hmac_key)
    out = {"ok": rep.ok, "problem_count": len(rep.problems)}
    if user["space_id"] is None:
        out["count"] = rep.count
        out["problems"] = rep.problems[:10]
    return out


# ---------------------------------------------------------------- القواعد والسياسات الفعّالة

def active_rules(ctx: Ctx, session: Session) -> dict:
    """القواعد كما هي في قاعدة البيانات (الإصدار الفعّال)، والسياسات التشغيلية. للقراءة فقط."""
    def fn(conn, user):
        rs_id = active_ruleset_id(conn)
        out: dict = {"ruleset_id": rs_id, "kind": ruleset_kind_of(conn, rs_id), "rules": [],
                     "policies": get_policies(conn)}
        if rs_id is None:
            return out
        label = conn.execute(text("SELECT label FROM ruleset_versions WHERE id = :i"), {"i": rs_id}).scalar_one()
        out["label"] = label
        rules = conn.execute(text(
            "SELECT id, code, version, rule_type, severity, alert_text, resolution_policy, existing_rx_policy,"
            " lookback_hours FROM rule_versions WHERE ruleset_version_id = :i ORDER BY code"), {"i": rs_id}).mappings()
        for r in rules:
            d = dict(r)
            d["conditions"] = [
                (c["med_a"], c["med_b"] or c["allergen"]) for c in conn.execute(text(
                    "SELECT ma.name AS med_a, mb.name AS med_b, al.name AS allergen FROM rule_conditions rc"
                    " JOIN medications ma ON ma.id = rc.medication_a_id"
                    " LEFT JOIN medications mb ON mb.id = rc.medication_b_id"
                    " LEFT JOIN allergens al ON al.id = rc.allergen_id WHERE rc.rule_version_id = :r ORDER BY rc.id"),
                    {"r": d["id"]}).mappings()]
            out["rules"].append(d)
        return out

    return read_as(ctx, session, ALL_ROLES, fn, "insights.rules")
