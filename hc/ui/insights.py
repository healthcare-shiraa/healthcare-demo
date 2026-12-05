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
from hc.i18n import tr
from hc.i18n import TrDict

DASHBOARD = "لوحة المؤشرات"
ALERTS = "سجل التنبيهات"
AUDIT = "سجل التدقيق"
RULES = "القواعد وحسابي"

ADM_OUTCOME = TrDict({"given": "أُعطيت", "not_given": "لم تُعطَ"})
OUTCOME = TrDict({"success": "نجحت", "denied": "مرفوضة", "validation_error": "مدخلات غير صالحة", "conflict": "تعارض",
           "busy": "النظام مشغول", "error": "خطأ"})
ENTITY = TrDict({"patient": "مريض", "prescription": "وصفة", "alert": "تنبيه", "dose": "جرعة", "referral": "إحالة"})
ACTION = TrDict({"patient.create": "تسجيل مريض", "patient.update": "تعديل بيانات مريض",
          "patient.set_allergies": "تحديث الحساسية", "patient.read": "قراءة مريض (مرفوضة)",
          "rx.create": "إنشاء وصفة", "rx.review": "مراجعة الصيدلي", "rx.recheck": "إعادة الفحص",
          "rx.stop": "إيقاف وصفة", "rx.read": "قراءة وصفة (مرفوضة)", "alert.resolve": "تسوية تنبيه",
          "alert.acknowledge": "إقرار بتنبيه", "dose.document": "توثيق جرعة", "dose.read": "قراءة جرعة (مرفوضة)",
          "referral.close": "إغلاق إحالة", "referral.read": "قراءة إحالة (مرفوضة)",
          "ai.explain": "طلب شرح من الذكاء الاصطناعي",
          "ai.explain_result": "نتيجة شرح الذكاء الاصطناعي"})
POLICY = TrDict({"dose_window_minutes": "نافذة استحقاق الجرعة (دقيقة)",
          "late_documentation_max_hours": "أقصى تأخير لتوثيق الجرعة (ساعة)",
          "max_treatment_days": "أقصى مدة للوصفة (يوم)",
          "missed_dose_sequence_policy": "سياسة الجرعة السابقة غير الموثقة"})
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
        st.caption(tr('{title}: لا توجد بيانات بعد.', title=title))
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
    st.caption(tr('الأرقام محصورة في نطاقك') + (tr(' (مساحة تجربتك فقط).') if ui.session.is_trial else tr(' (بيانات الفريق).'))
               + tr(' البيانات اصطناعية والقواعد توضيحية وغير معتمدة سريريًا.'))
    pt = d["patients"]
    if "prescriptions" not in d:  # موظف التسجيل
        section(tr('المرضى'), "user")
        _metric_row([(tr('المرضى'), pt["total"]),
                     (tr('حساسية غير مسجلة'), pt["allergy_status"].get("not_recorded", 0))])
        _bar(pt["allergy_status"], ALLERGY_STATUSES, tr('حالة الحساسية'))
        return

    rx, al, adm = d["prescriptions"], d["alerts"], d["administrations"]
    pending = al["by_state"].get("needs_resolution", 0) + al["by_state"].get("return_only", 0)
    _metric_row([(tr('المرضى'), pt["total"]), (tr('الوصفات'), rx["total"]),
                 (tr('بانتظار الصيدلي'), rx["by_status"].get("awaiting_pharmacist", 0)),
                 (tr('تنبيهات حرجة'), al["critical"])])
    _metric_row([(tr('حرجة غير مسوّاة'), pending), (tr('جرعات موثقة'), adm["total"]),
                 (tr('إحالات مفتوحة'), d["open_referrals"]),
                 (tr('محاولات توثيق مُنعت'), d["blocked_documentation"])])
    st.caption(tr('«محاولات توثيق مُنعت»: محاولات توثيق جرعة رفضها النظام (منها منع توثيق الإعطاء عند تنبيه حرج غير مسوّى). النظام يمنع التوثيق ولا يمنع الإعطاء الفعلي.'))
    c1, c2 = st.columns(2)
    with c1:
        _bar(rx["by_status"], RX_STATUS, tr('الوصفات حسب الحالة'))
        _bar(adm["by_outcome"], ADM_OUTCOME, tr('توثيق الجرعات حسب النتيجة'), "#175CD3")
    with c2:
        _bar(al["by_state"], {k: tr(v[0]) for k, v in ALERT_STATE.items()}, tr('التنبيهات حسب الحالة'), "#B54708")
        _bar(pt["allergy_status"], ALLERGY_STATUSES, tr('المرضى حسب حالة الحساسية'), "#344054")

    section(tr('تقرير التنبيهات حسب القاعدة'), "shield")
    rep = pd.DataFrame([{tr('القاعدة'): code, tr('عدد التنبيهات'): v["total"], tr('منها حرجة'): v["critical"]}
                        for code, v in sorted(al["by_rule"].items())])
    if rep.empty:
        st.caption(tr('لا توجد تنبيهات في نطاقك بعد.'))
    else:
        st.dataframe(rep, hide_index=True, width="stretch")
    summary = pd.DataFrame(
        [(tr('المرضى'), pt["total"]), (tr('الوصفات'), rx["total"])]
        + [(tr('وصفات: {get}', get=RX_STATUS.get(k, k)), v) for k, v in rx["by_status"].items()]
        + [(tr('التنبيهات'), al["total"]), (tr('تنبيهات حرجة'), al["critical"])]
        + [(tr('تنبيهات: {v}', v=tr(ALERT_STATE.get(k, (k,))[0])), v) for k, v in al["by_state"].items()]
        + [(tr('جرعات: {get}', get=ADM_OUTCOME.get(k, k)), v) for k, v in adm["by_outcome"].items()]
        + [(tr('إحالات مفتوحة'), d["open_referrals"]), (tr('محاولات توثيق مُنعت'), d["blocked_documentation"])],
        columns=[tr('المؤشر'), tr('القيمة')])
    _csv_button(summary, "health_care_report.csv", tr('تنزيل التقرير (CSV)'))


def _alerts(ui: UI) -> None:
    ok, rows = attempt(IN.alerts_log, ui.ctx, ui.session)
    if not ok:
        return
    st.caption(tr('كل التنبيهات في نطاقك، مع قرار الصيدلي ومن اتخذه ومتى. للقراءة فقط؛ التسوية تتم من «قائمة المراجعة».'))
    if not rows:
        st.info(tr('لا توجد تنبيهات في نطاقك بعد.'), icon=":material/info:")
        return
    states = sorted({r["state"] for r in rows})
    pick = st.multiselect(tr('الحالة'), states, format_func=lambda s: tr(ALERT_STATE.get(s, (s,))[0]), key="al_state",
                          placeholder=tr('كل الحالات'))
    df = pd.DataFrame([{
        tr('رقم'): r["id"], tr('الوصفة'): r["prescription_id"], tr('القاعدة'): r["code"],
        tr('النوع'): RULE_TYPE.get(r["rule_type"], r["rule_type"]), tr('الشدة'): SEVERITY.get(r["severity"], r["severity"]),
        tr('الحالة'): tr(ALERT_STATE.get(r["state"], (r["state"],))[0]), tr('المريض'): f'{r["mrn"]} · {r["patient_name"]}',
        tr('الدواء'): r["medication"], tr('مع'): r["related_medication"] or r["allergen_name"] or "—",
        tr('حالة الوصفة'): RX_STATUS.get(r["rx_status"], r["rx_status"]),
        tr('القرار بواسطة'): tr(r["resolved_by"] or r["acknowledged_by"]) or "—",
        tr('وقت القرار'): ui.t(r["resolved_at"] or r["acknowledged_at"]) if (r["resolved_at"] or r["acknowledged_at"]) else "—",
        tr('ملاحظة التسوية'): r["resolution_note"] or "—", "_state": r["state"],
    } for r in rows])
    if pick:
        df = df[df["_state"].isin(pick)]
    df = df.drop(columns=["_state"])
    st.dataframe(df, hide_index=True, width="stretch")
    _csv_button(df, "health_care_alerts.csv", tr('تنزيل سجل التنبيهات (CSV)'))


def _audit(ui: UI) -> None:
    st.caption(tr('أسطر السجل الخاصة بالمرضى') + ("" if ui.session.role == "registration" else
               tr(' والوصفات والتنبيهات والجرعات والإحالات')) + tr(' داخل نطاقك. السجل يُضاف إليه فقط ولا يُعدَّل.'))
    f1, f2, f3 = st.columns([2, 2, 1])
    with f1:
        outcome = st.selectbox(tr('النتيجة'), ["", *OUTCOME], format_func=lambda o: OUTCOME.get(o, tr('الكل')), key="au_out")
    with f2:
        action = st.selectbox(tr('العملية'), ["", *ACTION], format_func=lambda a: ACTION.get(a, tr('الكل')), key="au_act")
    with f3:
        limit = st.number_input(tr('الحد'), min_value=10, max_value=IN.AUDIT_LIMIT_MAX, value=100, step=10, key="au_lim")
    ok, rows = attempt(IN.audit_entries, ui.ctx, ui.session, limit=int(limit), outcome=outcome or None,
                       action=action or None)
    if ok:
        if not rows:
            st.info(tr('لا توجد أسطر مطابقة.'), icon=":material/info:")
        else:
            df = pd.DataFrame([{
                "#": r["seq"], tr('الوقت'): ui.t(r["occurred_at"]), tr('المستخدم'): r["actor_username"] or "—",
                tr('الدور'): ROLES.get(r["actor_role"], r["actor_role"] or "—"),
                tr('العملية'): ACTION.get(r["action"], r["action"]),
                tr('الكيان'): f'{ENTITY.get(r["entity_type"], r["entity_type"])} {r["entity_id"]}',
                tr('النتيجة'): OUTCOME.get(r["outcome"], r["outcome"]),
                tr('التفاصيل'): json.dumps(r["details"], ensure_ascii=False)[:160],
                tr('البصمة'): r["entry_hash_short"] + "…",
            } for r in rows])
            st.dataframe(df, hide_index=True, width="stretch")
            _csv_button(df, "health_care_audit.csv", tr('تنزيل الأسطر المعروضة (CSV)'))
    if st.button(tr('تحقّق من سلامة سلسلة السجل'), key="au_verify", icon=":material/verified_user:"):
        ok, rep = attempt(IN.audit_integrity, ui.ctx, ui.session)
        if ok and rep["ok"]:
            st.success(tr('السلسلة سليمة: بصمات HMAC متطابقة ولم يُعدَّل أي سطر')
                       + (tr(' ({count} سطرًا).', count=rep['count']) if "count" in rep else "."), icon=":material/check_circle:")
        elif ok:
            st.error(tr('السلسلة غير سليمة: {problem_count} مشكلة.', problem_count=rep['problem_count']), icon=":material/error:")
            for p in rep.get("problems", []):
                st.caption(str(p))


def _rules(ui: UI) -> None:
    s = ui.session
    card(tr('حسابي'), kv([(tr('الاسم'), tr(s.full_name)), (tr('الدور'), ROLES[s.role]),
                       (tr('نوع الحساب'), tr('حساب تجريبي داخل مساحة خاصة') if s.is_trial else tr('حساب فريق المشروع'))]), "user")
    section(tr('صلاحيات الأدوار (تُفرض في الخادم)'), "lock")
    st.dataframe(pd.DataFrame([{tr('الدور'): ROLES[r], tr('ما يستطيع فعله'): tr(t)} for r, t in PERMISSIONS]),
                 hide_index=True, width="stretch")
    ok, d = attempt(IN.active_rules, ui.ctx, ui.session)
    if not ok:
        return
    section(tr('القواعد الفعّالة (للقراءة فقط)'), "shield")
    if d["ruleset_id"] is None:
        st.info(tr('لم تُحمَّل مجموعة قواعد بعد.'), icon=":material/info:")
    else:
        kind = {"illustrative": tr('توضيحية — غير معتمدة سريريًا'), "test_fixture": tr('وهمية للاختبار'),
                "clinical": tr('سريرية')}.get(d["kind"], d["kind"])
        st.caption(tr('الإصدار {ruleset_id} · {get} · {kind}. غياب التنبيه لا يعني أن الدواء آمن سريريًا.', ruleset_id=d['ruleset_id'], get=d.get('label', ''), kind=kind))
        st.dataframe(pd.DataFrame([{
            tr('القاعدة'): r["code"], tr('النوع'): RULE_TYPE.get(r["rule_type"], r["rule_type"]),
            tr('الشدة'): SEVERITY.get(r["severity"], r["severity"]),
            tr('الشرط'): tr('، ').join(f"{a} + {b}" for a, b in r["conditions"]),
            tr('التسوية'): RESOLUTION_POLICY.get(r["resolution_policy"], r["resolution_policy"]),
            tr('الوصفة القائمة'): EXISTING_RX_POLICY.get(r["existing_rx_policy"], r["existing_rx_policy"]),
            tr('نافذة الاسترجاع (ساعة)'): r["lookback_hours"] if r["lookback_hours"] is not None else "—",
            tr('نص التنبيه'): tr(r["alert_text"]),
        } for r in d["rules"]]), hide_index=True, width="stretch")
    if d["policies"]:
        section(tr('السياسات التشغيلية'), "clock")
        st.markdown(kv([(POLICY.get(k, k), v) for k, v in d["policies"].items()]), unsafe_allow_html=True)


def render(ui: UI, page: str) -> None:
    {DASHBOARD: _dashboard, ALERTS: _alerts, AUDIT: _audit, RULES: _rules}[page](ui)
