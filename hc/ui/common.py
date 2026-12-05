"""مكونات مشتركة بين شاشات الأدوار: تشغيل العمليات وعرض الأخطاء، وتفاصيل الوصفة."""
from __future__ import annotations

from dataclasses import dataclass

import streamlit as st

from hc import prescriptions as RX
from hc.audit import Ctx
from hc.auth import Session
from hc.config import Config
from hc.errors import DomainError, OperationFailed, PermissionDenied
from hc.labels import (DOSE_STATUS, EXISTING_RX_POLICY, REFERRAL_ACTION, RESOLUTION_POLICY, RULE_TYPE, RX_STATUS,
                       SEVERITY, TIMING)
from hc.timefmt import to_display
from hc.ui.theme import TONES, alert_box, card, chip, e, icon, kv, section
from hc.i18n import tr, tr_join
from hc.i18n import TrDict

RX_TONE = {"awaiting_pharmacist": "warning", "approved": "success", "returned": "critical",
           "stopped": "neutral", "ended": "neutral"}
DOSE_TONE = {"due": "brand", "missed": "critical", "upcoming": "neutral", "given": "success",
             "not_given": "warning", "cancelled": "neutral", "unknown": "neutral"}
ALERT_STATE = {"needs_resolution": ("يحتاج تسوية بشروط القاعدة", "critical"),
               "return_only": ("إعادة إلزامية — لا يُعتمد", "critical"),
               "resolved": ("سُوّي", "success"), "needs_ack": ("يحتاج إقرارًا بالاطلاع", "warning"),
               "acknowledged": ("أُقرّ بالاطلاع", "success")}


@dataclass
class UI:
    ctx: Ctx
    cfg: Config
    session: Session

    def t(self, v) -> str:
        # عزل اتجاه النص (LRI…PDI) حتى لا ينعكس «التاريخ الوقت» داخل سطر عربي
        out = to_display(v, self.cfg.display_tz)
        return out if out == "—" else "\u2066" + out + "\u2069"


# رموز تعني أن الجلسة لم تعد صالحة: نعيد المستخدم لصفحة الدخول برسالة واضحة بدل خطأ في كل قسم
SESSION_END = {"inactive_or_missing", "stale_session", "trial_space_ended", "trial_space_expired",
               "trial_space_invalid", "trial_space_required"}
TITLES = TrDict({"validation_error": "تحقق من المدخلات", "denied": "غير مسموح", "conflict": "تعارض",
          "busy": "النظام مشغول"})


PRIVACY_NOTE = ("بيانات اصطناعية فقط: لا تكتب في الأسباب والملاحظات أسماء أو أرقام هوية أو هواتف أو أي بيانات شخصية "
                "حقيقية. الفحص الآلي يرفض الأرقام الطويلة والبريد الإلكتروني فقط، ولا يكتشف كل البيانات الشخصية.")


def privacy_note() -> None:
    """تحذير يُعرض تحت حقول النص الحر (الأسباب والملاحظات)."""
    st.caption(":material/privacy_tip: " + tr(PRIVACY_NOTE))


def show_error(err: Exception) -> None:
    if isinstance(err, PermissionDenied) and err.code in SESSION_END:
        if st.session_state.get("session") is not None:
            st.session_state.clear()
            st.session_state["login_notice"] = tr(err.message)
            st.rerun()
    msg = tr(getattr(err, "message", str(err)))  # رسائل الخادم تُحفظ بالعربية وتُترجم عند العرض
    if isinstance(err, OperationFailed):
        st.error(tr('**تعذّر التنفيذ** — {msg} أعد المحاولة بعد قليل.', msg=msg), icon=":material/cloud_off:")
        return
    title = TITLES.get(getattr(err, "outcome", ""), tr('تعذّر التنفيذ'))
    st.error(f"**{title}** — {msg}", icon=":material/error:")


def flash_and_rerun(message: str) -> None:
    """بعد كل حفظ ناجح نعيد رسم الصفحة حتى تعرض كل الأقسام البيانات المحدثة."""
    st.session_state["flash"] = message
    st.rerun()


def attempt(fn, *args, **kwargs):
    """ينفذ عملية خادم ويعرض الخطأ بوضوح. يعيد (نجحت؟، النتيجة)."""
    try:
        return True, fn(*args, **kwargs)
    except (DomainError, OperationFailed) as err:
        show_error(err)
        return False, None


def rx_chip(status: str) -> str:
    return chip(RX_STATUS[status], RX_TONE[status])


def dose_chip(status: str) -> str:
    return chip(DOSE_STATUS[status], DOSE_TONE[status])


def alert_card(a: dict) -> None:
    tone = "critical" if a["severity"] == "critical" else "warning"
    state_label, state_tone = ALERT_STATE[a["state"]]
    state_label = tr(state_label)
    related = (tr('حساسية مسجلة: {allergen_name}', allergen_name=a['allergen_name']) if a.get("allergen_name")
               else tr('يتداخل مع الوصفة رقم {related_prescription_id} ({get})', related_prescription_id=a['related_prescription_id'], get=a.get('related_medication')))
    fg, bg, bd = TONES[tone]
    synthetic = {"test_fixture": chip(tr('قاعدة وهمية للاختبار — غير سريرية'), "warning", "flask"),
                 "illustrative": chip(tr('قاعدة توضيحية — غير معتمدة سريريًا'), "warning", "flask")}.get(
        a.get("ruleset_kind"), "")
    st.markdown(
        tr('<div class="hc-alert" style="--fg:{fg};--bg2:{bg};--bd:{bd}"><div class="hd">{icon}{e} · {e2} · {code} (إصدار {version})<span style="margin-inline-start:auto">{chip}</span></div><div class="bd">{alert_text}</div><div class="bd"><b>السبب:</b> {related}</div><div class="ft">سياسة التسوية: {e3} · أثره على الوصفة القائمة: {e4} {synthetic}</div></div>', fg=fg, bg=bg, bd=bd, icon=icon('alert', 18, fg), e=e(SEVERITY[a['severity']]), e2=e(RULE_TYPE[a['rule_type']]), code=e(a['code']), version=e(a['version']), chip=chip(state_label, state_tone), alert_text=e(tr(a['alert_text'])), related=e(related), e3=e(RESOLUTION_POLICY[a['resolution_policy']]), e4=e(EXISTING_RX_POLICY[a['existing_rx_policy']]), synthetic=synthetic), unsafe_allow_html=True)
    if a["state"] == "resolved":
        items = tr('؛ ').join(f"{q['seq']}) {tr(q['text'])}: " + (tr('مؤكَّد') if q["confirmed"] else (q["text_value"] or ""))
                          for q in a["requirements"])
        st.caption(tr('سُوّي بواسطة {resolved_by} — {items}', resolved_by=a['resolved_by'], items=items) + (tr(' — ملاحظة: {resolution_note}', resolution_note=a['resolution_note'])
                                                                     if a["resolution_note"] else ""))
    elif a["state"] == "acknowledged":
        st.caption(tr('أقرّ بالاطلاع: {acknowledged_by}', acknowledged_by=a['acknowledged_by']))


def rx_summary(ui: UI, d: dict) -> None:
    med = d["medication"]
    card(tr('الوصفة رقم {id}', id=d['id']), kv([
        (tr('الدواء'), med["name"]), (tr('الجرعة'), f"{d['dose']} {tr(med['unit'])}"), (tr('التكرار'), tr(d["frequency"]["label"])),
        (tr('بداية العلاج'), ui.t(d["start_at"])), (tr('نهاية العلاج'), ui.t(d["end_at"])),
        (tr('الطبيب الواصف'), tr(d["prescriber"]["full_name"])), (tr('أُنشئت'), ui.t(d["created_at"])),
        (tr('مجموعة القواعد'), tr('إصدار {ruleset_version_id}', ruleset_version_id=d['ruleset_version_id'])),
    ]) + f'<div style="margin-top:10px">{rx_chip(d["display_status"])}</div>', ic="pill")


def doses_strip(ui: UI, doses: list[dict]) -> None:
    if not doses:
        st.caption(tr('لا توجد جرعات مقررة بعد (تُولَّد عند اعتماد الصيدلي).'))
        return
    cells = []
    for x in doses:
        fg, bg, bd = TONES[DOSE_TONE[x["status"]]]
        extra = ""
        if x.get("adm_id"):
            extra = f"<br>{e(tr(x['nurse_name']))}"
            if x.get("late_documentation"):
                extra += tr(' · توثيق متأخر')
        cells.append(tr('<div class="hc-dose" style="--fg:{fg};--bg2:{bg};--bd:{bd}"><b>الجرعة {dose_number}</b>{e}<br>{e2}{extra}</div>', fg=fg, bg=bg, bd=bd, dose_number=x['dose_number'], e=e(ui.t(x['scheduled_at'])), e2=e(DOSE_STATUS[x['status']]), extra=extra))
    st.markdown('<div class="hc-doses">' + "".join(cells) + "</div>", unsafe_allow_html=True)


def administrations_table(ui: UI, doses: list[dict]) -> None:
    rows = [x for x in doses if x.get("adm_id")]
    if not rows:
        return
    st.dataframe([{
        tr('الجرعة'): x["dose_number"], tr('الموعد'): ui.t(x["scheduled_at"]), tr('النتيجة'): DOSE_STATUS[x["outcome"]],
        tr('الجرعة الفعلية'): x["actual_dose"] or "—",
        tr('وقت الإعطاء (كما أدخله الممرض)'): ui.t(x["administered_at_reported"]),
        tr('وقت التوثيق (الخادم)'): ui.t(x["documented_at"]),
        tr('التوقيت'): TIMING.get(x.get("timing"), "—"), tr('توثيق متأخر'): tr('نعم') if x.get("late_documentation") else tr('لا'),
        tr('سبب عدم الإعطاء'): tr(x["not_given_reason"]) or "—", tr('سبب التأخير'): x["late_reason"] or "—",
        tr('الممرض'): tr(x["nurse_name"]), tr('تحذيرات'): tr_join(x["warnings"]) or "—",
    } for x in rows], hide_index=True, width="stretch")


def rx_detail(ui: UI, rx_id: int, *, show_audit: bool = True) -> dict | None:
    ok, d = attempt(RX.get_detail, ui.ctx, ui.session, rx_id)
    if not ok:
        return None
    from hc.ui.theme import patient_banner
    patient_banner(d["patient"], d["patient"]["allergies"])
    rx_summary(ui, d)
    section(tr('التنبيهات'), "alert")
    if not d["alerts"]:
        alert_box("info", tr('لم تُنتج القواعد المحمّلة أي تنبيه لهذه الوصفة.'),
                  foot=tr('غياب التنبيه لا يعني أن الدواء آمن؛ الفحص يقتصر على القواعد المحمّلة.'), ic="info")
    for a in d["alerts"]:
        alert_card(a)
        explain_button(ui, a["id"], view_rx_id=rx_id, key_prefix=f"ai_rx{rx_id}")
    for a in d["incoming_alerts"]:
        resolved = tr('سُوّي') if a["resolved"] else tr('غير محلول')
        alert_box("critical" if a["severity"] == "critical" and not a["resolved"] else "info",
                  tr('تنبيه على وصفة أحدث يشير إلى هذه الوصفة: {code} ({resolved})', code=a['code'], resolved=resolved),
                  tr('الوصفة رقم {prescription_id} ({other_medication}) — {alert_text}', prescription_id=a['prescription_id'], other_medication=a['other_medication'], alert_text=tr(a['alert_text'])),
                  tr('أثره على جرعات هذه الوصفة: {v}', v=EXISTING_RX_POLICY[a['existing_rx_policy']]))
        explain_button(ui, a["id"], view_rx_id=rx_id, key_prefix=f"ai_rx{rx_id}")
    section(tr('قرار الصيدلي'), "shield")
    if d["review"]:
        r = d["review"]
        tone = "success" if r["decision"] == "approved" else "critical"
        alert_box(tone, (tr('اعتُمدت') if r["decision"] == "approved" else tr('أُعيدت للطبيب')) + f" — {tr(r['pharmacist_name'])}",
                  tr(r["note"]) if r["note"] else "", ui.t(r["created_at"]), ic="check" if tone == "success" else "block")
    else:
        st.caption(tr('لم يُسجَّل قرار بعد.'))
    if d["stop"]:
        s = d["stop"]
        alert_box("neutral", tr('أُوقفت الوصفة — {stopped_by_name}', stopped_by_name=s['stopped_by_name']), s["reason"], ui.t(s["stopped_at"]), ic="block")
    section(tr('الجرعات'), "clock")
    doses_strip(ui, d["doses"])
    administrations_table(ui, d["doses"])
    if show_audit:
        with st.expander(tr('سجل الوصفة (من سجل التدقيق)'), icon=":material/history:"):
            ok, trail = attempt(RX.rx_audit_trail, ui.ctx, ui.session, rx_id)
            if ok and trail:
                st.dataframe([{"#": t["seq"], tr('الوقت'): ui.t(t["occurred_at"]), tr('المستخدم'): t["actor_username"],
                               tr('الدور'): t["actor_role"] or "—", tr('العملية'): t["action"], tr('النتيجة'): t["outcome"]}
                              for t in trail], hide_index=True, width="stretch")
    return d


def referral_line(ui: UI, r: dict) -> str:
    base = (tr('الوصفة {prescription_id} · {medication} · الجرعة {dose_number} ({scheduled_at}) · السبب: {reason}', prescription_id=r['prescription_id'], medication=r['medication'], dose_number=r['dose_number'], scheduled_at=ui.t(r['scheduled_at']), reason=tr(r['reason'])))
    if r.get("closure_action"):
        base += tr(' · أُغلقت: {v}', v=REFERRAL_ACTION[r['closure_action']])
    return base


# ---------------------------------------------------------------- «اشرح لي هذا التنبيه» (ذكاء اصطناعي، تفسيري فقط)

AI_REASON = TrDict({"service_error": "تعذّر الاتصال بخدمة الذكاء الاصطناعي", "rate_limited": "بلغت طلبات الشرح حدها لهذه الساعة",
             "provider_rate_limited": "بلغت الخدمة المجانية للمزوّد حدها الآن",
             "model_unavailable": "النموذج المحدد غير متاح في حساب المزوّد",
             "forbidden_content": "رُفض المخرج لأنه تضمّن محتوى غير مسموح (جرعة أو بديل أو توصية)",
             "rule_code_missing": "رُفض المخرج لأنه لم يذكر رمز القاعدة",
             "other_rule_mentioned": "رُفض المخرج لأنه ذكر قاعدة أخرى",
             "unknown_medication_or_allergen": "رُفض المخرج لأنه ذكر اسم دواء أو حساسية",
             "format": "رُفض المخرج لأن صيغته غير مكتملة", "too_long": "رُفض المخرج لطوله", "empty": "المخرج فارغ",
             "not_arabic": "رُفض المخرج لأنه ليس بالعربية", "not_english": "رُفض المخرج لأنه ليس بالإنجليزية", "busy": "النظام مشغول الآن", "ui_error": "تعذّر الشرح الآلي"})


def explain_button(ui: UI, alert_id: int, *, view_rx_id: int | None = None, key_prefix: str = "ai") -> None:
    """زر الشرح تحت التنبيه. القرار يبقى للقاعدة والصيدلي؛ الزر لا يغيّر شيئًا."""
    from hc import ai_explain as AX
    if not getattr(ui.cfg, "ai_api_key", None) or not getattr(ui.cfg, "ai_model", None):
        st.caption(tr(':material/smart_toy: «اشرح لي هذا التنبيه»: ') + AX.disabled_message(ui.cfg))
        return
    k = f"{key_prefix}_{alert_id}"
    if st.button(tr('اشرح لي هذا التنبيه'), key=f"{k}_btn", icon=":material/smart_toy:",
                 help=tr('شرح مبسّط بحسب دورك يولّده نموذج ذكاء اصطناعي عبر {provider} من حقائق القاعدة وسير العمل فقط، دون بيانات المريض أو الوصفة.', provider=getattr(ui.cfg, "ai_provider", None) or AX.PROVIDER)):
        try:
            with st.spinner(tr('نطلب الشرح…')):
                st.session_state[k] = AX.explain(ui.ctx, ui.session, ui.cfg, alert_id, view_rx_id=view_rx_id)
        except AX.ExplainUnavailable as err:
            st.session_state[k] = err
        except (DomainError, OperationFailed) as err:
            show_error(err)
        except Exception:  # noqa: BLE001 — أي خطأ غير متوقع في الميزة لا يُسقط الصفحة ولا يعرض تفاصيل داخلية
            st.session_state[k] = "ui_error"
    res = st.session_state.get(k)
    if res is None:
        return
    if isinstance(res, Exception):
        st.caption(str(res))
        return
    if res == "ui_error":
        st.caption(tr('تعذّر الشرح الآلي الآن. التنبيه وقرارات النظام أعلاه كما هي.'))
        return
    if res.source == "ai":
        label = AX.ai_label(res.model, getattr(ui.cfg, "ai_provider", None)) if res.real_model else tr('مخرج نموذج وهمي للاختبار فقط — ليس ذكاءً اصطناعيًا.')
        st.markdown(f'<div class="hc-ai"><div class="lb">{icon("info", 16, "#175CD3")}{e(label)}</div>'
                    f'<div class="tx">{e(res.text)}</div></div>', unsafe_allow_html=True)
    else:
        st.markdown(tr('<div class="hc-ai fb"><div class="lb">{icon}{e} — يُعرض نص القاعدة الأصلي بدلًا منه (ليس شرحًا من الذكاء الاصطناعي).</div><div class="tx">{text}</div></div>', icon=icon('alert', 16, '#B54708'), e=e(AI_REASON.get(res.reason, tr('تعذّر الشرح الآلي'))), text=e(res.text)),
                    unsafe_allow_html=True)
