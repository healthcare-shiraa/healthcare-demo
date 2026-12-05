"""شاشات موظف التسجيل."""
from __future__ import annotations

import streamlit as st

from hc import patients as P
from hc.trial import SYNTHETIC_NAMES
from hc.ui.common import UI, attempt, flash_and_rerun, privacy_note
from hc.ui.theme import allergy_chip, chip, e, empty, kpis, page_header, patient_banner, section
from hc.i18n import tr

FILE_PAGE = "ملف المريض"
PAGES = ["المرضى", "إضافة مريض", FILE_PAGE]
STATUS_TONE = {"has_allergies": ("critical", "alert"), "none_known": ("success", "check"),
               "not_recorded": ("warning", "alert")}
NAV_KEY = "nav_registration"   # مفتاح قائمة التنقل لدور موظف التسجيل (app.py: nav_<role>)


def _open_file(patient_id: int) -> None:
    """ينقل إلى «ملف المريض» مع تحديد المريض المطلوب. يُستدعى كـ on_click قبل إعادة رسم الصفحة."""
    st.session_state[NAV_KEY] = FILE_PAGE
    st.session_state["reg_patient"] = patient_id
    st.session_state.pop("reg_last_created", None)


def allergen_picker(ui: UI, key: str, default_ids=(), default_status: str = "not_recorded"):
    ok, allergens = attempt(P.list_allergens, ui.ctx, ui.session)
    allergens = allergens or []
    options = list(P.ALLERGY_STATUSES)
    # نموذج التعديل يبدأ من الحالة المحفوظة فعلًا، حتى لا يمسحها حفظ غير مقصود
    status = st.radio(tr('حالة الحساسية'), options, index=options.index(default_status), key=f"{key}_status",
                      format_func=lambda s: P.ALLERGY_STATUSES[s], horizontal=True)
    ids: list[int] = []
    if status == "has_allergies":
        if not allergens:
            st.warning(tr('قائمة الحساسيات المعتمدة لم تُحمَّل بعد، فلا يمكن اختيار حساسية.'))
        else:
            names = {a["id"]: a["name"] for a in allergens}
            ids = st.multiselect(tr('الحساسيات'), list(names), default=[i for i in default_ids if i in names],
                                 format_func=lambda i: names[i], key=f"{key}_ids")
    return status, ids


def render(ui: UI, page: str) -> None:
    if page == 'المرضى':
        page_header(tr('سجل المرضى'), tr('كل المرضى المسجلين وحالة بيانات الحساسية لديهم'))
        ok, rows = attempt(P.list_patients, ui.ctx, ui.session)
        rows = rows or []
        kpis([(tr('إجمالي المرضى'), len(rows), "brand"),
              (tr('حساسية لم تُسجَّل'), sum(r["allergy_status"] == "not_recorded" for r in rows), "warning"),
              (tr('لديهم حساسية مسجلة'), sum(r["allergy_status"] == "has_allergies" for r in rows), "critical"),
              (tr('لا حساسية معروفة'), sum(r["allergy_status"] == "none_known" for r in rows), "success")])
        q = st.text_input(tr('بحث بالاسم أو رقم المريض'), placeholder=tr('مثال: HC-0001'), key="reg_search",
                          icon=":material/search:")
        if q:
            rows = [r for r in rows if q.strip().lower() in (r["full_name"] + " " + r["mrn"]).lower()]
        if not rows:
            empty(tr('لا يوجد مرضى مطابقون.') if q else tr('لا يوجد مرضى مسجلون بعد.'))
            return
        # كل سطر في السجل له زر «فتح الملف» (أوضح وأسهل باللمس من جدول بلا إجراءات)
        for r in rows:
            with st.container(border=True, key=f"pt_row_{r['id']}"):
                c1, c2 = st.columns([4, 1.3], vertical_alignment="center")
                c1.markdown(
                    tr('<div class="hc-pt-row"><b>{mrn}</b> — {full_name} · العمر {age}<div class="hc-muted">أُنشئ {created_at}', mrn=e(r['mrn']), full_name=e(r['full_name']), age=e(r['age']), created_at=ui.t(r['created_at']))
                    + (tr(' · آخر تعديل {updated_at}', updated_at=ui.t(r['updated_at'])) if r["updated_at"] else "")
                    + f'</div><div>{chip(P.ALLERGY_STATUSES[r["allergy_status"]], *STATUS_TONE[r["allergy_status"]])}</div></div>',
                    unsafe_allow_html=True)
                c2.button(tr('فتح الملف'), key=f"open_{r['id']}", icon=":material/folder_open:", width="stretch",
                          on_click=_open_file, args=(r["id"],))
        return

    if page == 'إضافة مريض':
        page_header(tr('تسجيل مريض جديد'), tr('يولّد النظام رقم المريض تلقائيًا. استخدم بيانات اصطناعية فقط.'))
        # بلا st.form: اختيار «توجد حساسية» يجب أن يُظهر قائمة الحساسيات فورًا
        n = st.session_state.get("new_patient_n", 0)
        with st.container(border=True):
            c1, c2 = st.columns([3, 1])
            if ui.session.is_trial:  # الخادم يفرض القائمة نفسها؛ هذا لتسهيل الاختيار فقط
                name = c1.selectbox(tr('الاسم الاصطناعي (اختر من القائمة)'), SYNTHETIC_NAMES, key=f"np_name_{n}")
            else:
                name = c1.text_input(tr('الاسم الافتراضي (اصطناعي)'), key=f"np_name_{n}")
            age = c2.text_input(tr('العمر (18 فأكثر)'), key=f"np_age_{n}")
            status, ids = allergen_picker(ui, f"new{n}")
            st.caption(tr('«لم تُسجَّل» تعني أن البيانات غير معروفة بعد، ولا تعني عدم وجود حساسية. لا يستطيع الطبيب إرسال وصفة لمريض حالته «لم تُسجَّل».'))
            if st.button(tr('حفظ المريض'), type="primary", icon=":material/person_add:"):
                ok, p = attempt(P.create_patient, ui.ctx, ui.session, full_name=name, age=age,
                                allergy_status=status, allergen_ids=ids)
                if ok:
                    st.session_state["new_patient_n"] = n + 1  # نموذج فارغ للمريض التالي
                    st.session_state["reg_last_created"] = {"id": p["id"], "mrn": p["mrn"]}
                    flash_and_rerun(tr('حُفظ المريض برقم {mrn}', mrn=p['mrn']))
        last = st.session_state.get("reg_last_created")
        if last:
            st.button(tr('فتح ملف المريض {mrn}', mrn=last['mrn']), key="open_last_created", type="primary",
                      icon=":material/folder_open:", on_click=_open_file, args=(last["id"],))
        return

    # ملف المريض
    page_header(tr(FILE_PAGE), tr('تعديل البيانات والحساسيات، مع الاحتفاظ بتاريخ كل حساسية'))
    ok, rows = attempt(P.list_patients, ui.ctx, ui.session)
    if not rows:
        empty(tr('لا يوجد مرضى مسجلون بعد.'))
        return
    labels = {r["id"]: f"{r['mrn']} — {r['full_name']}" for r in rows}
    if st.session_state.get("reg_patient") not in labels:  # اختيار قديم لم يعد في القائمة
        st.session_state.pop("reg_patient", None)
    # لا يُفتح أي مريض تلقائيًا: يُفتح المريض المحدد فقط (من السجل، أو بعد الحفظ، أو من هذه القائمة)
    choice = st.selectbox(tr('اختر المريض'), list(labels), format_func=labels.get, key="reg_patient", index=None,
                          placeholder=tr('اختر مريضًا من القائمة'))
    if choice is None:
        empty(tr('اختر مريضًا من القائمة أعلاه، أو افتح ملفه من صفحة «المرضى».'))
        return
    ok, p = attempt(P.get_patient, ui.ctx, ui.session, choice)
    if not ok:
        return
    patient_banner(p, p["allergen_names"])
    left, right = st.columns(2, gap="large")
    with left:
        section(tr('البيانات الأساسية'), "user")
        with st.form(f"edit_{choice}"):
            if ui.session.is_trial:
                opts = list(SYNTHETIC_NAMES) if p["full_name"] in SYNTHETIC_NAMES else [p["full_name"], *SYNTHETIC_NAMES]
                name = st.selectbox(tr('الاسم (قائمة الأسماء الاصطناعية)'), opts, index=opts.index(p["full_name"]))
            else:
                name = st.text_input(tr('الاسم'), value=p["full_name"])
            age = st.text_input(tr('العمر'), value=str(p["age"]))
            st.caption(tr('نسخة السجل: {row_version} — إذا عدّل غيرك السجل بعد فتحه سيُرفض الحفظ لحماية بياناته.', row_version=p['row_version']))
            if st.form_submit_button(tr('حفظ البيانات'), type="primary", icon=":material/save:"):
                ok, _ = attempt(P.update_patient, ui.ctx, ui.session, choice, expected_version=p["row_version"],
                                full_name=name, age=age)
                if ok:
                    flash_and_rerun(tr('حُفظ التعديل'))
    with right:
        section(tr('الحساسيات'), "alert")
        with st.container(border=True):  # بلا st.form حتى تتجاوب القائمة مع تغيير الحالة فورًا
            status, ids = allergen_picker(ui, f"edit{choice}_v{p['row_version']}", p["allergen_ids"],
                                          p["allergy_status"])
            reason = st.text_input(tr('سبب إزالة الحساسية (إلزامي عند إزالة حساسية مسجلة)'),
                                   key=f"rm_reason_{choice}_v{p['row_version']}")
            privacy_note()
            if st.button(tr('حفظ الحساسيات'), type="primary", icon=":material/save:"):
                ok, _ = attempt(P.set_allergies, ui.ctx, ui.session, choice, expected_version=p["row_version"],
                                allergy_status=status, allergen_ids=ids, removal_reason=reason)
                if ok:
                    flash_and_rerun(tr('حُفظت الحساسيات'))
    section(tr('تاريخ الحساسيات'), "clock")
    ok, hist = attempt(P.allergy_history, ui.ctx, ui.session, choice)
    if not hist:
        st.caption(tr('لا توجد سطور حساسية مسجلة لهذا المريض.'))
    else:
        st.dataframe([{tr('الحساسية'): h["allergen_name"], tr('سُجّلت'): ui.t(h["recorded_at"]), tr('سجّلها'): h["recorded_by"],
                       tr('الحالة'): tr('حالية') if h["removed_at"] is None else tr('أُزيلت'),
                       tr('أُزيلت'): ui.t(h["removed_at"]), tr('أزالها'): h["removed_by"] or "—",
                       tr('سبب الإزالة'): h["removal_reason"] or "—"} for h in hist],
                     hide_index=True, width="stretch")
