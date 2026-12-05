"""شاشات الممرض: جدول الإعطاء والتوثيق."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st

from hc import administration as AD
from hc import prescriptions as RX
from hc import reference as REF
from hc.labels import DOSE_STATUS, RX_STATUS
from hc.timefmt import local_to_utc
from hc.ui.common import UI, attempt, dose_chip, explain_button, flash_and_rerun, privacy_note, rx_detail, rx_summary
from hc.ui.theme import alert_box, empty, kpis, page_header, patient_banner, section
from hc.i18n import tr

PAGES = ["جدول الإعطاء", "الوصفات السارية"]
UPCOMING_HOURS = 12  # نطاق العرض فقط (ليس قيمة سريرية): ما يظهر من الجرعات القادمة في الجدول


def _dose_table(ui: UI, rows: list[dict]) -> None:
    st.dataframe([{tr('الموعد'): ui.t(r["scheduled_at"]), tr('الحالة'): DOSE_STATUS[r["status"]],
                   tr('المريض'): f"{r['mrn']} — {r['patient_name']}", tr('الدواء'): r["medication"],
                   tr('الجرعة المقررة'): f"{r['planned_dose']} {tr(r['unit'])}", tr('رقم الجرعة'): r["dose_number"],
                   tr('الوصفة'): r["prescription_id"]} for r in rows], hide_index=True, width="stretch")


def _document(ui: UI, dose: dict) -> None:
    ok, ctxd = attempt(AD.dose_context, ui.ctx, ui.session, dose["id"])
    ok2, d = attempt(RX.get_detail, ui.ctx, ui.session, dose["prescription_id"])
    if not (ok and ok2):
        return
    patient_banner(d["patient"], d["patient"]["allergies"])
    rx_summary(ui, d)
    st.markdown(tr('**الجرعة {dose_number}** — موعدها {scheduled_at} — الكمية المقررة {planned_dose} {unit} &nbsp; {dose_chip}', dose_number=dose['dose_number'], scheduled_at=ui.t(dose['scheduled_at']), planned_dose=dose['planned_dose'], unit=dose['unit'], dose_chip=dose_chip(dose['status'])),
                unsafe_allow_html=True)
    if d["review"]:
        st.caption(tr('قرار الصيدلي: اعتماد — {pharmacist_name} ({created_at})', pharmacist_name=d['review']['pharmacist_name'], created_at=ui.t(d['review']['created_at']))
                   + (f" — {tr(d['review']['note'])}" if d["review"]["note"] else ""))
    for b in ctxd["blocks"]:
        alert_box("critical", tr('يُمنع توثيق الإعطاء الآن'), b, tr('يمكن توثيق «لم تُعطَ» مع السبب.'), ic="block")
    # شرح تنبيهات المنع الحرجة غير المسوّاة (على هذه الوصفة أو على وصفة أحدث تشير إليها)
    for a in ([x for x in d["alerts"] if x["severity"] == "critical" and x["state"] != "resolved"]
              + [x for x in d["incoming_alerts"] if x["severity"] == "critical" and not x["resolved"]]):
        explain_button(ui, a["id"], view_rx_id=dose["prescription_id"], key_prefix=f"ai_nu{dose['id']}")
    for wmsg in ctxd["warnings"]:
        alert_box("warning", tr('تحذير (لا يمنع التوثيق، ويُحفظ معه)'), wmsg)

    section(tr('التحقق والتوثيق'), "shield")
    outcome = st.radio(tr('النتيجة'), ["given", "not_given"], horizontal=True, key=f"oc_{dose['id']}",
                       format_func={"given": tr('أُعطيت'), "not_given": tr('لم تُعطَ')}.get)
    tz = ZoneInfo(ui.cfg.display_tz)
    with st.form(f"doc_{dose['id']}"):
        c1, c2 = st.columns([1, 2])
        mrn = c1.text_input(tr('رقم المريض كما على سوار التعريف'), placeholder="HC-0000")
        with c2:
            vm = st.checkbox(tr('تحققتُ من الدواء: {name} — {planned_dose} {unit}', name=d['medication']['name'], planned_dose=dose['planned_dose'], unit=dose['unit']))
            vp = st.checkbox(tr('تحققتُ من قرار الصيدلي (معتمدة)'))
        kw: dict = {}
        if outcome == "given":
            c3, c4, c5 = st.columns(3)
            actual = c3.text_input(tr('الجرعة الفعلية المعطاة ({unit})', unit=dose['unit']))
            now_local = datetime.now(tz).replace(second=0, microsecond=0)
            ad = c4.date_input(tr('تاريخ الإعطاء الفعلي'), value=now_local.date())
            at = c5.time_input(tr('وقت الإعطاء الفعلي'), value=now_local.time(), step=timedelta(minutes=1))
            st.caption(tr('وقت الإعطاء يُدخله الممرض ويُحفظ كما أُدخل؛ وقت التوثيق يضعه الخادم تلقائيًا. إذا اختلفت الجرعة الفعلية عن المقررة لا تُسجَّل «أُعطيت».'))
            kw = dict(actual_dose=actual, administered_at=local_to_utc(ad, at, ui.cfg.display_tz))
        else:
            ok, reasons = attempt(REF.list_not_given_reasons, ui.ctx, ui.session)
            rmap = {r["id"]: r for r in reasons or []}
            rid = st.selectbox(tr('سبب عدم الإعطاء'), list(rmap), format_func=lambda i: tr(rmap[i]["label"]))
            rtext = st.text_input(tr('توضيح السبب (إلزامي لبعض الأسباب)'))
            ref = st.checkbox(tr('إحالة الحالة للطبيب الواصف'))
            rnote = st.text_input(tr('ملاحظة الإحالة (اختيارية)'))
            kw = dict(not_given_reason_id=rid, reason_text=rtext, create_referral=ref, referral_note=rnote)
        late = st.text_input(tr('سبب التأخير (إلزامي إذا كان التوثيق بعد نهاية النافذة الزمنية)'))
        privacy_note()
        if st.form_submit_button(tr('توثيق'), type="primary", icon=":material/assignment_turned_in:"):
            ok, res = attempt(AD.record_administration, ui.ctx, ui.session, dose["id"], verified_mrn=mrn,
                              verified_medication=vm, verified_pharmacist_decision=vp, outcome=outcome,
                              late_reason=late, **kw)
            if ok:
                msg = tr('وُثّقت الجرعة: ') + (tr('أُعطيت') if outcome == "given" else tr('لم تُعطَ'))
                if res["late_documentation"]:
                    msg += tr(' (توثيق متأخر)')
                if res["referral_id"]:
                    msg += tr(' — وأُحيلت للطبيب')
                flash_and_rerun(msg)


def render(ui: UI, page: str) -> None:
    if page == 'جدول الإعطاء':
        page_header(tr('جدول الإعطاء'), tr('الجرعات المستحقة والفائتة والقادمة للوصفات المعتمدة'))
        ok, rows = attempt(AD.dose_worklist, ui.ctx, ui.session, include_upcoming_hours=UPCOMING_HOURS)
        rows = rows or []
        due = [r for r in rows if r["status"] == "due"]
        missed = [r for r in rows if r["status"] == "missed"]
        upcoming = [r for r in rows if r["status"] == "upcoming"]
        unknown = [r for r in rows if r["status"] == "unknown"]
        kpis([(tr('مستحقة الآن'), len(due), "brand"), (tr('فائتة غير موثقة'), len(missed), "critical"),
              (tr('قادمة خلال {UPCOMING_HOURS} ساعة', UPCOMING_HOURS=UPCOMING_HOURS), len(upcoming), "neutral")])
        if unknown:
            alert_box("warning", tr('إعداد النافذة الزمنية غير معتمد بعد'),
                      tr('لا يمكن حساب استحقاق الجرعات ولا توثيقها حتى يُضبط الإعداد.'))
        if not rows:
            empty(tr('لا توجد جرعات للعرض.'))
            return
        for title, group in ((tr('مستحقة الآن'), due), (tr('فائتة غير موثقة'), missed), (tr('قادمة'), upcoming)):
            if group:
                section(title, "clock")
                _dose_table(ui, group)
        selectable = due + missed + upcoming
        if not selectable:
            return
        lab = {r["id"]: tr('{v} · {scheduled_at} · {mrn} — {patient_name} · {medication} (جرعة {dose_number})', v=DOSE_STATUS[r['status']], scheduled_at=ui.t(r['scheduled_at']), mrn=r['mrn'], patient_name=r['patient_name'], medication=r['medication'], dose_number=r['dose_number']) for r in selectable}
        did = st.selectbox(tr('اختر الجرعة للتحقق والتوثيق'), list(lab), format_func=lab.get, key="nu_dose")
        _document(ui, next(r for r in selectable if r["id"] == did))
        return

    page_header(tr('الوصفات السارية'), tr('الوصفات المعتمدة والموقوفة وسجل جرعاتها'))
    ok, rows = attempt(RX.list_prescriptions, ui.ctx, ui.session)
    rows = [r for r in rows or [] if r["status"] in ("approved", "stopped")]
    if not rows:
        empty(tr('لا توجد وصفات معتمدة.'))
        return
    st.dataframe([{tr('رقم'): r["id"], tr('المريض'): f"{r['mrn']} — {r['patient_name']}", tr('الدواء'): r["medication"],
                   tr('الحالة'): RX_STATUS[r["display_status"]], tr('بداية'): ui.t(r["start_at"]), tr('نهاية'): ui.t(r["end_at"])}
                  for r in rows], hide_index=True, width="stretch")
    lab = {r["id"]: f"#{r['id']} · {r['medication']} · {r['mrn']} — {r['patient_name']}" for r in rows}
    rid = st.selectbox(tr('عرض الوصفة'), list(lab), format_func=lab.get, key="nu_rx")
    rx_detail(ui, rid)
