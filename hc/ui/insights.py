"""صفحات مشتركة بين الأدوار: لوحة المؤشرات والتقارير، وسجل التنبيهات والقرارات، وسجل التدقيق،
والقواعد الفعّالة وحسابي. كلها للقراءة فقط وتعتمد على hc/insights.py (الصلاحيات والنطاق في الخادم)."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from hc import insights as IN
from hc.access import CLINICAL
from hc.auth import ROLES
from hc.labels import EXISTING_RX_POLICY, RESOLUTION_POLICY, RULE_TYPE, RX_STATUS, SEVERITY
from hc.patients import ALLERGY_STATUSES
from hc.ui.common import ALERT_STATE, UI, attempt
from hc.ui.theme import card, e, kv, section

DASHBOARD = "لوحة المؤشرات"
ALERTS = "سجل التنبيهات"
AUDIT = "سجل التدقيق"
RULES = "القواعد وحسابي"

ADM_OUTCOME = {"given": "أُعطيت", "not_given": "لم تُعطَ"}
OUTCOME = {"success": "نجحت", "denied": "مرفوضة", "validation_error": "مدخلات غير صالحة", "conflict": "تعارض",
           "busy": "النظام مشغول", "error": "خطأ"}
ENTITY = {"patient": "مريض", "prescription": "وصفة", "alert": "تنبيه", "dose": "جرعة", "referral": "إحالة"}
ACTION = {"patient.create": "تسجيل مريض", "patient.update": "تعديل بيانات مريض",
          "patient.set_allergies": "تحديث الحساسية", "patient.read": "قراءة مريض (مرفوضة)",
          "rx.create": "إنشاء وصفة", "rx.review": "مراجعة الصيدلي", "rx.recheck": "إعادة الفحص",
          "rx.stop": "إيقاف وصفة", "rx.read": "قراءة وصفة (مرفوضة)", "alert.resolve": "تسوية تنبيه",
          "alert.acknowledge": "إقرار بتنبيه", "dose.document": "توثيق جرعة", "dose.read": "قراءة جرعة (مرفوضة)",
          "referral.close": "إغلاق إحالة", "referral.read": "قراءة إحالة (مرفوضة)",
          "ai.explain": "طلب شرح من الذكاء الاصطناعي",
          "ai.explain_result": "نتيجة شرح الذكاء الاصطناعي"}
POLICY = {"dose_window_minutes": "نافذة استحقاق الجرعة (دقيقة)",
          "late_documentation_max_hours": "أقصى تأخير لتوثيق الجرعة (ساعة)",
          "max_treatment_days": "أقصى مدة للوصفة (يوم)",
          "missed_dose_sequence_policy": "سياسة الجرعة السابقة غير الموثقة"}
PERMISSIONS = (
    ("registration", "تسجيل المرضى وتعديل بياناتهم وحالة الحساسية."),
    ("doctor", "إنشاء الوصفات وإيقاف وصفاته، وإغلاق إحالات الممرض على وصفاته."),
    ("pharmacist", "تسوية التنبيهات الحرجة أو الإقرار بغير الحرجة، وإعادة الفحص، واعتماد الوصفة أو إعادتها."),
    ("nurse", "التحقق من المريض والجرعة، وتوثيق «أُعطيت» أو «لم تُعطَ» مع إحالة. يُمنع توثيق «أُعطيت» "
              "عند تنبيه حرج غير مسوّى."),
)


def pages_for(role: str) -> list[str]:
    return [DASHBOARD, ALERTS, AUDIT, RULES] if role in CLINICAL else [DASHBOARD, AUDIT, RULES]


def _bar(data: dict[str, int], labels: dict[str, str], title: str, color: str = "#0E6E74") -> None:
    """رسم أعمدة أفقية بـ HTML (يعمل مع اتجاه RTL، بلا مكتبة رسوم خارجية)."""
    rows = [(labels.get(k, k), v) for k, v in sorted(data.items(), key=lambda kv: -kv[1]) if v]
    if not rows:
        st.caption(f"{title}: لا توجد بيانات بعد.")
        return
    top = max(v for _, v in rows)
    bars = "".join(
        f'<div class="r"><span class="l">{e(lbl)}</span><span class="t"><span class="f" '
        f'style="width:{max(4, round(100 * v / top))}%;background:{color}"></span></span><b>{v}</b></div>'
        for lbl, v in rows)
    st.markdown(f'<div class="hc-bars"><div class="h">{e(title)}</div>{bars}</div>', unsafe_allow_html=True)


def _metric_row(items: list[tuple[str, object]]) -> None:
    cols = st.columns(len(items))
    for col, (label, value) in zip(cols, items):
        col.metric(label, value)


def _csv_button(df: pd.DataFrame, name: str, label: str) -> None:
    st.download_button(label, df.to_csv(index=False).encode("utf-8-sig"), file_name=name, mime="text/csv",
                       icon=":material/download:", key=f"csv_{name}")


def _dashboard(ui: UI) -> None:
    ok, d = attempt(IN.dashboard, ui.ctx, ui.session)
    if not ok:
        return
    st.caption("الأرقام محصورة في نطاقك" + (" (مساحة تجربتك فقط)." if ui.session.is_trial else " (بيانات الفريق).")
               + " البيانات اصطناعية والقواعد توضيحية وغير معتمدة سريريًا.")
    pt = d["patients"]
    if "prescriptions" not in d:  # موظف التسجيل
        section("المرضى", "user")
        _metric_row([("المرضى", pt["total"]),
                     ("حساسية غير مسجلة", pt["allergy_status"].get("not_recorded", 0))])
        _bar(pt["allergy_status"], ALLERGY_STATUSES, "حالة الحساسية")
        return

    rx, al, adm = d["prescriptions"], d["alerts"], d["administrations"]
    pending = al["by_state"].get("needs_resolution", 0) + al["by_state"].get("return_only", 0)
    _metric_row([("المرضى", pt["total"]), ("الوصفات", rx["total"]),
                 ("بانتظار الصيدلي", rx["by_status"].get("awaiting_pharmacist", 0)),
                 ("تنبيهات حرجة", al["critical"])])
    _metric_row([("حرجة غير مسوّاة", pending), ("جرعات موثقة", adm["total"]),
                 ("إحالات مفتوحة", d["open_referrals"]),
                 ("محاولات توثيق مُنعت", d["blocked_documentation"])])
    st.caption("«محاولات توثيق مُنعت»: محاولات توثيق جرعة رفضها النظام (منها منع توثيق الإعطاء عند تنبيه حرج "
               "غير مسوّى). النظام يمنع التوثيق ولا يمنع الإعطاء الفعلي.")
    c1, c2 = st.columns(2)
    with c1:
        _bar(rx["by_status"], RX_STATUS, "الوصفات حسب الحالة")
        _bar(adm["by_outcome"], ADM_OUTCOME, "توثيق الجرعات حسب النتيجة", "#175CD3")
    with c2:
        _bar(al["by_state"], {k: v[0] for k, v in ALERT_STATE.items()}, "التنبيهات حسب الحالة", "#B54708")
        _bar(pt["allergy_status"], ALLERGY_STATUSES, "المرضى حسب حالة الحساسية", "#344054")

    section("تقرير التنبيهات حسب القاعدة", "shield")
    rep = pd.DataFrame([{"القاعدة": code, "عدد التنبيهات": v["total"], "منها حرجة": v["critical"]}
                        for code, v in sorted(al["by_rule"].items())])
    if rep.empty:
        st.caption("لا توجد تنبيهات في نطاقك بعد.")
    else:
        st.dataframe(rep, hide_index=True, width="stretch")
    summary = pd.DataFrame(
        [("المرضى", pt["total"]), ("الوصفات", rx["total"])]
        + [(f"وصفات: {RX_STATUS.get(k, k)}", v) for k, v in rx["by_status"].items()]
        + [("التنبيهات", al["total"]), ("تنبيهات حرجة", al["critical"])]
        + [(f"تنبيهات: {ALERT_STATE.get(k, (k,))[0]}", v) for k, v in al["by_state"].items()]
        + [(f"جرعات: {ADM_OUTCOME.get(k, k)}", v) for k, v in adm["by_outcome"].items()]
        + [("إحالات مفتوحة", d["open_referrals"]), ("محاولات توثيق مُنعت", d["blocked_documentation"])],
        columns=["المؤشر", "القيمة"])
    _csv_button(summary, "health_care_report.csv", "تنزيل التقرير (CSV)")


def _alerts(ui: UI) -> None:
    ok, rows = attempt(IN.alerts_log, ui.ctx, ui.session)
    if not ok:
        return
    st.caption("كل التنبيهات في نطاقك، مع قرار الصيدلي ومن اتخذه ومتى. للقراءة فقط؛ التسوية تتم من «قائمة المراجعة».")
    if not rows:
        st.info("لا توجد تنبيهات في نطاقك بعد.", icon=":material/info:")
        return
    states = sorted({r["state"] for r in rows})
    pick = st.multiselect("الحالة", states, format_func=lambda s: ALERT_STATE.get(s, (s,))[0], key="al_state",
                          placeholder="كل الحالات")
    df = pd.DataFrame([{
        "رقم": r["id"], "الوصفة": r["prescription_id"], "القاعدة": r["code"],
        "النوع": RULE_TYPE.get(r["rule_type"], r["rule_type"]), "الشدة": SEVERITY.get(r["severity"], r["severity"]),
        "الحالة": ALERT_STATE.get(r["state"], (r["state"],))[0], "المريض": f'{r["mrn"]} · {r["patient_name"]}',
        "الدواء": r["medication"], "مع": r["related_medication"] or r["allergen_name"] or "—",
        "حالة الوصفة": RX_STATUS.get(r["rx_status"], r["rx_status"]),
        "القرار بواسطة": r["resolved_by"] or r["acknowledged_by"] or "—",
        "وقت القرار": ui.t(r["resolved_at"] or r["acknowledged_at"]) if (r["resolved_at"] or r["acknowledged_at"]) else "—",
        "ملاحظة التسوية": r["resolution_note"] or "—", "_state": r["state"],
    } for r in rows])
    if pick:
        df = df[df["_state"].isin(pick)]
    df = df.drop(columns=["_state"])
    st.dataframe(df, hide_index=True, width="stretch")
    _csv_button(df, "health_care_alerts.csv", "تنزيل سجل التنبيهات (CSV)")


def _audit(ui: UI) -> None:
    st.caption("أسطر السجل الخاصة بالمرضى" + ("" if ui.session.role == "registration" else
               " والوصفات والتنبيهات والجرعات والإحالات") + " داخل نطاقك. السجل يُضاف إليه فقط ولا يُعدَّل.")
    f1, f2, f3 = st.columns([2, 2, 1])
    with f1:
        outcome = st.selectbox("النتيجة", ["", *OUTCOME], format_func=lambda o: OUTCOME.get(o, "الكل"), key="au_out")
    with f2:
        action = st.selectbox("العملية", ["", *ACTION], format_func=lambda a: ACTION.get(a, "الكل"), key="au_act")
    with f3:
        limit = st.number_input("الحد", min_value=10, max_value=IN.AUDIT_LIMIT_MAX, value=100, step=10, key="au_lim")
    ok, rows = attempt(IN.audit_entries, ui.ctx, ui.session, limit=int(limit), outcome=outcome or None,
                       action=action or None)
    if ok:
        if not rows:
            st.info("لا توجد أسطر مطابقة.", icon=":material/info:")
        else:
            df = pd.DataFrame([{
                "#": r["seq"], "الوقت": ui.t(r["occurred_at"]), "المستخدم": r["actor_username"] or "—",
                "الدور": ROLES.get(r["actor_role"], r["actor_role"] or "—"),
                "العملية": ACTION.get(r["action"], r["action"]),
                "الكيان": f'{ENTITY.get(r["entity_type"], r["entity_type"])} {r["entity_id"]}',
                "النتيجة": OUTCOME.get(r["outcome"], r["outcome"]),
                "التفاصيل": json.dumps(r["details"], ensure_ascii=False)[:160],
                "البصمة": r["entry_hash_short"] + "…",
            } for r in rows])
            st.dataframe(df, hide_index=True, width="stretch")
            _csv_button(df, "health_care_audit.csv", "تنزيل الأسطر المعروضة (CSV)")
    if st.button("تحقّق من سلامة سلسلة السجل", key="au_verify", icon=":material/verified_user:"):
        ok, rep = attempt(IN.audit_integrity, ui.ctx, ui.session)
        if ok and rep["ok"]:
            st.success("السلسلة سليمة: بصمات HMAC متطابقة ولم يُعدَّل أي سطر"
                       + (f' ({rep["count"]} سطرًا).' if "count" in rep else "."), icon=":material/check_circle:")
        elif ok:
            st.error(f'السلسلة غير سليمة: {rep["problem_count"]} مشكلة.', icon=":material/error:")
            for p in rep.get("problems", []):
                st.caption(str(p))


def _rules(ui: UI) -> None:
    s = ui.session
    card("حسابي", kv([("الاسم", s.full_name), ("الدور", ROLES[s.role]),
                       ("نوع الحساب", "حساب تجريبي داخل مساحة خاصة" if s.is_trial else "حساب فريق المشروع")]), "user")
    section("صلاحيات الأدوار (تُفرض في الخادم)", "lock")
    st.dataframe(pd.DataFrame([{"الدور": ROLES[r], "ما يستطيع فعله": t} for r, t in PERMISSIONS]),
                 hide_index=True, width="stretch")
    ok, d = attempt(IN.active_rules, ui.ctx, ui.session)
    if not ok:
        return
    section("القواعد الفعّالة (للقراءة فقط)", "shield")
    if d["ruleset_id"] is None:
        st.info("لم تُحمَّل مجموعة قواعد بعد.", icon=":material/info:")
    else:
        kind = {"illustrative": "توضيحية — غير معتمدة سريريًا", "test_fixture": "وهمية للاختبار",
                "clinical": "سريرية"}.get(d["kind"], d["kind"])
        st.caption(f'الإصدار {d["ruleset_id"]} · {d.get("label", "")} · {kind}. '
                   "غياب التنبيه لا يعني أن الدواء آمن سريريًا.")
        st.dataframe(pd.DataFrame([{
            "القاعدة": r["code"], "النوع": RULE_TYPE.get(r["rule_type"], r["rule_type"]),
            "الشدة": SEVERITY.get(r["severity"], r["severity"]),
            "الشرط": "، ".join(f"{a} + {b}" for a, b in r["conditions"]),
            "التسوية": RESOLUTION_POLICY.get(r["resolution_policy"], r["resolution_policy"]),
            "الوصفة القائمة": EXISTING_RX_POLICY.get(r["existing_rx_policy"], r["existing_rx_policy"]),
            "نافذة الاسترجاع (ساعة)": r["lookback_hours"] if r["lookback_hours"] is not None else "—",
            "نص التنبيه": r["alert_text"],
        } for r in d["rules"]]), hide_index=True, width="stretch")
    if d["policies"]:
        section("السياسات التشغيلية", "clock")
        st.markdown(kv([(POLICY.get(k, k), v) for k, v in d["policies"].items()]), unsafe_allow_html=True)


def render(ui: UI, page: str) -> None:
    {DASHBOARD: _dashboard, ALERTS: _alerts, AUDIT: _audit, RULES: _rules}[page](ui)
