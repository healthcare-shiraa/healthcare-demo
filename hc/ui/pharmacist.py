"""شاشات الصيدلي السريري."""
from __future__ import annotations

import streamlit as st

from hc import prescriptions as RX
from hc import review as RV
from hc.labels import RX_STATUS
from hc.ui.common import (UI, alert_card, attempt, explain_button, flash_and_rerun, privacy_note, referral_line,
                          rx_detail, rx_summary)
from hc.ui.theme import alert_box, empty, kpis, page_header, patient_banner, section
from hc.i18n import tr

PAGES = ["قائمة المراجعة", "المراجعات السابقة", "الإحالات"]


def _queue_table(ui: UI, rows: list[dict]) -> None:
    st.dataframe([{tr('رقم'): r["id"], tr('المريض'): f"{r['mrn']} — {r['patient_name']}", tr('الدواء'): r["medication"],
                   tr('الجرعة'): f"{r['dose']} {tr(r['unit'])}", tr('الطبيب'): tr(r["prescriber_name"]),
                   tr('تنبيهات حرجة'): r["critical_count"], tr('كل التنبيهات'): r["alert_count"],
                   tr('أُنشئت'): ui.t(r["created_at"])} for r in rows], hide_index=True, width="stretch")


def _alert_actions(ui: UI, a: dict) -> None:
    alert_card(a)
    explain_button(ui, a["id"], view_rx_id=a["prescription_id"], key_prefix="ai_ph")
    if a["state"] == "needs_resolution":
        with st.form(f"resolve_{a['id']}"):
            st.markdown(tr('**تسوية التنبيه — يجب استيفاء كل شروط القاعدة:**'))
            evidence = {}
            for q in a["requirements"]:
                if q["evidence"] == "confirm":
                    evidence[q["id"]] = st.checkbox(f"{q['seq']}) {tr(q['text'])}", key=f"q_{a['id']}_{q['id']}")
                else:
                    evidence[q["id"]] = st.text_input(f"{q['seq']}) {tr(q['text'])}", key=f"q_{a['id']}_{q['id']}")
            note = st.text_input(tr('ملاحظة إضافية (اختيارية — لا تحل محل أي شرط)'), key=f"n_{a['id']}")
            privacy_note()
            if st.form_submit_button(tr('تسجيل التسوية'), type="primary", icon=":material/verified:"):
                ok, _ = attempt(RV.resolve_alert, ui.ctx, ui.session, a["id"], evidence=evidence, note=note)
                if ok:
                    flash_and_rerun(tr('سُوّي التنبيه {code}', code=a['code']))
    elif a["state"] == "needs_ack":
        if st.button(tr('أُقرّ بالاطلاع على التنبيه {code}', code=a['code']), key=f"ack_{a['id']}", icon=":material/visibility:"):
            ok, _ = attempt(RV.acknowledge_alert, ui.ctx, ui.session, a["id"])
            if ok:
                flash_and_rerun(tr('سُجّل الإقرار بالتنبيه {code}', code=a['code']))
    elif a["state"] == "return_only":
        st.caption(tr('قاعدة هذا التنبيه لا تقبل التسوية؛ القرار المتاح هو إعادة الوصفة للطبيب.'))


def render(ui: UI, page: str) -> None:
    if page == 'قائمة المراجعة':
        page_header(tr('قائمة المراجعة'), tr('كل وصفة تمر عليك قبل وصولها للممرض، بتنبيهات أو بدونها'))
        ok, rows = attempt(RX.list_prescriptions, ui.ctx, ui.session, status="awaiting_pharmacist")
        rows = sorted(rows or [], key=lambda r: (-r["critical_count"], r["id"]))
        kpis([(tr('بانتظار المراجعة'), len(rows), "warning"),
              (tr('فيها تنبيه حرج'), sum(r["critical_count"] > 0 for r in rows), "critical"),
              (tr('بلا تنبيهات'), sum(r["alert_count"] == 0 for r in rows), "success")])
        if not rows:
            empty(tr('لا توجد وصفات بانتظار المراجعة.'))
            return
        _queue_table(ui, rows)
        lab = {r["id"]: f"#{r['id']} · {r['medication']} · {r['mrn']} — {r['patient_name']}"
               + (tr(' · {critical_count} حرج', critical_count=r['critical_count']) if r["critical_count"] else "") for r in rows}
        rid = st.selectbox(tr('الوصفة قيد المراجعة'), list(lab), format_func=lab.get, key="ph_rx")
        ok, d = attempt(RX.get_detail, ui.ctx, ui.session, rid)
        if not ok:
            return
        patient_banner(d["patient"], d["patient"]["allergies"])
        rx_summary(ui, d)
        c1, c2 = st.columns([3, 1])
        c1.caption(tr('إذا تغيّرت حساسيات المريض أو أدويته بعد إنشاء الوصفة، أعد الفحص قبل القرار. النظام يرفض الاعتماد إذا ظهرت تنبيهات جديدة لم تُراجع.'))
        if c2.button(tr('إعادة الفحص'), icon=":material/refresh:", key=f"recheck_{rid}"):
            ok, n = attempt(RV.recheck, ui.ctx, ui.session, rid)
            if ok:
                flash_and_rerun(tr('لا تنبيهات جديدة.') if n == 0 else tr('سُجّل {n} تنبيه جديد؛ راجعه أدناه.', n=n))
        section(tr('التنبيهات'), "alert")
        if not d["alerts"]:
            alert_box("info", tr('لم تُنتج القواعد المحمّلة أي تنبيه لهذه الوصفة.'),
                      foot=tr('غياب التنبيه لا يعني أن الدواء آمن؛ الفحص يقتصر على القواعد المحمّلة.'), ic="info")
        for a in d["alerts"]:
            _alert_actions(ui, a)
        section(tr('القرار'), "shield")
        pending = [a for a in d["alerts"] if a["state"] in ("needs_resolution", "needs_ack", "return_only")]
        if pending:
            alert_box("warning", tr('الاعتماد غير متاح بعد'),
                      tr('تنبيهات تحتاج إجراء: ') + tr('، ').join(a["code"] for a in pending)
                      + tr('. الإعادة للطبيب متاحة دائمًا.'))
        left, right = st.columns(2, gap="large")
        with left:
            with st.form(f"approve_{rid}"):
                note = st.text_input(tr('ملاحظة الاعتماد (اختيارية)'))
                privacy_note()
                if st.form_submit_button(tr('اعتماد الوصفة'), type="primary", icon=":material/check_circle:",
                                         disabled=bool(pending)):
                    ok, n = attempt(RV.approve, ui.ctx, ui.session, rid, note=note)
                    if ok:
                        flash_and_rerun(tr('اعتُمدت الوصفة رقم {rid} وولّدت {n} جرعة مقررة.', rid=rid, n=n))
        with right:
            with st.form(f"return_{rid}"):
                note = st.text_input(tr('سبب الإعادة للطبيب (إلزامي)'))
                privacy_note()
                if st.form_submit_button(tr('إعادة للطبيب'), icon=":material/undo:"):
                    ok, _ = attempt(RV.return_to_doctor, ui.ctx, ui.session, rid, note=note)
                    if ok:
                        flash_and_rerun(tr('أُعيدت الوصفة رقم {rid} للطبيب.', rid=rid))
        return

    if page == 'المراجعات السابقة':
        page_header(tr('المراجعات السابقة'), tr('الوصفات التي سُجّل لها قرار'))
        ok, rows = attempt(RX.list_prescriptions, ui.ctx, ui.session)
        rows = [r for r in rows or [] if r["status"] != "awaiting_pharmacist"]
        if not rows:
            empty(tr('لا توجد مراجعات سابقة.'))
            return
        st.dataframe([{tr('رقم'): r["id"], tr('المريض'): f"{r['mrn']} — {r['patient_name']}", tr('الدواء'): r["medication"],
                       tr('الحالة'): RX_STATUS[r["display_status"]], tr('الطبيب'): tr(r["prescriber_name"])} for r in rows],
                     hide_index=True, width="stretch")
        lab = {r["id"]: f"#{r['id']} · {r['medication']} · {r['mrn']}" for r in rows}
        rid = st.selectbox(tr('عرض الوصفة'), list(lab), format_func=lab.get, key="ph_hist")
        rx_detail(ui, rid)
        return

    page_header(tr('الإحالات'), tr('للاطلاع: جرعات لم تُعطَ وأُحيلت للطبيب الواصف'))
    ok, refs = attempt(RX.list_referrals, ui.ctx, ui.session, open_only=False)
    if not refs:
        empty(tr('لا توجد إحالات.'))
    for r in refs or []:
        alert_box("info" if r["closure_action"] else "warning", f"{r['mrn']} — {r['patient_name']}",
                  referral_line(ui, r), tr('أحالها: {nurse_name}', nurse_name=r['nurse_name']), ic="info")
