"""Health Care — واجهة النموذج الأولي.

الواجهة لا تقرر الصلاحيات ولا السلامة: كل عملية تمر بدوال الخادم في hc/ التي تفحص
المستخدم ودوره والقواعد من قاعدة البيانات. إخفاء الأزرار هنا للراحة فقط.
"""
from __future__ import annotations

import streamlit as st

from hc.audit import Ctx
from hc.auth import ROLES, Session, end_trial, login, logout, switch_trial_role
from hc.config import load_config
from hc.db import check_db_env, make_engine
from hc.errors import ConfigError, DomainError, EnvironmentMismatch, OperationFailed
from hc.reference import status_summary
from hc.schema import missing_tables
from hc.ui import doctor, insights, nurse, pharmacist, registration
from hc.scenarios import GUIDE, start_seeded_trial
from hc.ui.common import UI, show_error
from hc.ui.theme import LOGO, disclaimer, e, env_banner, icon, initials, inject_css, logo

st.set_page_config(page_title="Health Care", page_icon="⚕️", layout="wide", initial_sidebar_state="auto")
inject_css()

ROLE_PAGES = {"registration": registration, "doctor": doctor, "pharmacist": pharmacist, "nurse": nurse}


@st.cache_resource
def get_runtime():
    cfg = load_config({k: str(v) for k, v in st.secrets.items() if not isinstance(v, dict)})
    engine = make_engine(cfg.database_url)
    check_db_env(engine, cfg.env)
    missing = missing_tables(engine)
    if missing:
        raise ConfigError("قاعدة البيانات تحتاج تحديث المخطط لهذه النسخة (شغّل init-database). الجداول الناقصة: "
                          + "، ".join(missing))
    return Ctx(engine=engine, hmac_key=cfg.audit_hmac_key, env=cfg.env,
               allow_illustrative=cfg.allow_illustrative), cfg


try:
    ctx, cfg = get_runtime()
except (ConfigError, EnvironmentMismatch) as err:
    st.error(f"لا يمكن تشغيل التطبيق: {err}")
    st.stop()

try:
    summary = status_summary(ctx)
except Exception:  # noqa: BLE001 — لا نوقف الواجهة بسبب شريط معلومات
    summary = {"synthetic": False, "ruleset": None, "kind": None, "policies": []}

session: Session | None = st.session_state.get("session")

# ---------------------------------------------------------------- الدخول
TRIAL_CARDS = (  # الترتيب يتبع دورة العمل
    ("registration", "idcard", "جرّب كموظف تسجيل", "يسجّل مريضًا اصطناعيًا ويوثّق حالة الحساسية."),
    ("doctor", "steth", "جرّب كطبيب", "ينشئ وصفة؛ يفحصها النظام بالقواعد الثابتة قبل إرسالها."),
    ("pharmacist", "pill", "جرّب كصيدلي", "يراجع التنبيهات ويسوّيها، ثم يعتمد الوصفة أو يعيدها."),
    ("nurse", "syringe", "جرّب كممرض", "يتحقق من المريض والجرعة ثم يوثّق الإعطاء أو عدمه."),
)
ROLE_ICON = {"registration": "idcard", "doctor": "steth", "pharmacist": "pill", "nurse": "syringe"}


def _to_login(notice: str | None = None) -> None:
    """إنهاء الجلسة في الواجهة والعودة لصفحة الدخول (مع رسالة اختيارية)."""
    st.session_state.clear()
    if notice:
        st.session_state["login_notice"] = notice
    st.rerun()


def _login_form() -> None:
    with st.form("login"):
        st.markdown("**تسجيل الدخول**")
        username = st.text_input("اسم المستخدم")
        password = st.text_input("كلمة السر", type="password")
        if st.form_submit_button("دخول", type="primary", icon=":material/login:", width="stretch"):
            try:
                st.session_state["session"] = login(ctx, username, password)
                st.rerun()
            except (DomainError, OperationFailed) as err:
                show_error(err)
    st.caption("حسابات الفريق يُنشئها فريق المشروع من خارج التطبيق؛ لا يوجد تسجيل ذاتي.")


def _start_trial(role: str) -> None:
    try:
        with st.spinner("نجهّز مساحة تجربتك والمرضى الاصطناعيين…"):
            s, seed = start_seeded_trial(ctx, role, cfg.trial_passwords)
    except (DomainError, OperationFailed) as err:
        show_error(err)
        return
    st.session_state["session"] = s
    st.session_state["trial_seed"] = {"patients": seed.patients, "problems": seed.problems,
                                      "block_steps": seed.block_steps}
    st.session_state["show_guide"] = True
    st.rerun()


# ---------------------------------------------------------------- الدخول
if session is None:
    _, mid, _ = st.columns([1, 2.4, 1])
    with mid:
        st.markdown(f'<div class="hc-login-hero">{logo(56)}<h1>Health Care</h1>'
                    f'<p>نظام سلامة استخدام الأدوية · المستشفى الافتراضي</p></div>', unsafe_allow_html=True)
        env_banner(cfg.env, summary["synthetic"], summary["kind"])
        if "login_notice" in st.session_state:
            st.info(st.session_state.pop("login_notice"), icon=":material/info:")
        cards = [c for c in TRIAL_CARDS if c[0] in cfg.trial_passwords]
        if cards:
            st.markdown('<div class="hc-try-intro"><h2>جرّب النظام دون تسجيل</h2><p>اختر دورًا لتبدأ. تحصل على '
                        'مساحة تجربة خاصة بك فيها مرضى اصطناعيون جاهزون، ولا يراها زائر آخر. يمكنك تبديل الدور '
                        'داخل المساحة نفسها لإكمال الدورة. القواعد توضيحية وغير معتمدة سريريًا.</p></div>',
                        unsafe_allow_html=True)
            for i in range(0, len(cards), 2):
                cols = st.columns(2, gap="medium")
                for col, (role, ic, label, desc) in zip(cols, cards[i:i + 2]):
                    with col, st.container(key=f"hc_rolecard_{role}"):
                        st.markdown(f'<div class="hc-role"><div class="ic">{icon(ic, 22, "#0E6E74")}</div>'
                                    f'<div><b>{e(ROLES[role])}</b><span>{e(desc)}</span></div></div>',
                                    unsafe_allow_html=True)
                        if st.button(label, key=f"try_{role}", type="primary", width="stretch",
                                     icon=":material/play_arrow:"):
                            _start_trial(role)
            st.caption("تحديث الصفحة أو فتح تبويب أو جهاز آخر يبدأ تجربة جديدة بمساحة جديدة.")
            with st.expander("دخول أعضاء فريق المشروع", icon=":material/lock:"):
                _login_form()
        else:
            _login_form()
        disclaimer()
    st.stop()

# ---------------------------------------------------------------- الإطار
module = ROLE_PAGES[session.role]


def _exit() -> None:
    """الخروج: للفريق تسجيل خروج عادي؛ للزائر «إنهاء التجربة» يلغي رمز المساحة في الخادم فورًا."""
    if session.is_trial:
        try:
            end_trial(ctx, session)
            msg = "انتهت تجربتك، وأُلغيت مساحتها في الخادم. يمكنك بدء تجربة جديدة."
        except (DomainError, OperationFailed):
            msg = "انتهت جلسة التجربة. يمكنك بدء تجربة جديدة."
    else:
        try:
            logout(ctx, session)
        except (DomainError, OperationFailed):
            pass
        msg = "سُجّل خروجك."
    _to_login(msg)


def _switch(role: str) -> None:
    try:
        new = switch_trial_role(ctx, session, role, cfg.trial_passwords)
    except (DomainError, OperationFailed) as err:
        show_error(err)
        return
    st.session_state["session"] = new
    st.session_state["flash"] = f"أنت الآن تعمل بدور {ROLES[role]} داخل مساحة تجربتك نفسها."
    st.rerun()


exit_label = "إنهاء التجربة" if session.is_trial else "تسجيل الخروج"
with st.sidebar:
    st.markdown(f'<div class="hc-brand">{LOGO}<div><b>Health Care</b><small>سلامة استخدام الأدوية</small></div></div>'
                f'<div class="hc-user"><div class="hc-avatar">{e(initials(session.full_name))}</div><div>'
                f'<div class="n">{e(session.full_name)}</div><div class="r">{e(ROLES[session.role])}</div>'
                + ('<span class="hc-trial-chip">حساب تجريبي عام</span>' if session.is_trial else '')
                + '</div></div>', unsafe_allow_html=True)
    if summary["ruleset"]:
        kind_ar = {"test_fixture": " (وهمية للاختبار)", "illustrative": " (توضيحية — غير معتمدة)"}
        st.caption(f"مجموعة القواعد الفعّالة: إصدار {summary['ruleset']}" + kind_ar.get(summary["kind"], ""))
    else:
        st.caption("لم تُحمَّل مجموعة قواعد بعد.")
    st.caption(f"البيئة: {cfg.env} · التوقيت: {cfg.display_tz}")
    if st.button(exit_label, key="side_exit", icon=":material/logout:", width="stretch"):
        _exit()

# الشريط العلوي: ظاهر على الجوال أيضًا (الشريط الجانبي يُطوى على الشاشات الصغيرة)
with st.container(key="hc_topbar"):
    who, act = st.columns([3, 2], vertical_alignment="center")
    with who:
        st.markdown(
            f'<div class="hc-top-who">{logo(30)}<div><div class="nm">{e(session.full_name)}</div>'
            f'<div class="rl">{icon(ROLE_ICON[session.role], 14, "#0E6E74")}{e(ROLES[session.role])}'
            + ('<span class="hc-trial-chip">تجربة · مساحة خاصة بك</span>' if session.is_trial else '')
            + '</div></div></div>', unsafe_allow_html=True)
    with act:
        b1, b2 = st.columns(2)
        with b1:
            if session.is_trial:
                with st.popover("تبديل الدور", icon=":material/swap_horiz:", width="stretch"):
                    st.caption("تنتقل إلى دور آخر داخل مساحتك نفسها، فتبقى بياناتك كما هي.")
                    for role in ROLES:
                        if role != session.role and role in cfg.trial_passwords:
                            if st.button(ROLES[role], key=f"switch_{role}", width="stretch",
                                         icon=":material/arrow_back:"):
                                _switch(role)
            else:
                if st.button("تبديل الحساب", key="top_switch", icon=":material/switch_account:", width="stretch",
                             help="يسجّل خروجك ويعيدك إلى صفحة الدخول"):
                    _exit()
        with b2:
            if st.button(exit_label, key="top_exit", icon=":material/logout:", width="stretch"):
                _exit()
    if session.is_trial:
        st.markdown('<div class="hc-top-note">تحديث الصفحة أو إغلاقها يبدأ تجربة جديدة؛ تنقّل من القائمة أدناه.</div>',
                    unsafe_allow_html=True)

env_banner(cfg.env, summary["synthetic"], summary["kind"])

# التنقل مباشرة تحت الشريط العلوي والتحذير، قبل دليل التجربة، حتى لا يدفعه الدليل إلى أسفل الشاشة على الجوال
with st.container(key="hc_nav"):
    page = st.radio("القسم", module.PAGES + insights.pages_for(session.role), key=f"nav_{session.role}",
                    horizontal=True, label_visibility="collapsed")

if session.is_trial:
    seed = st.session_state.get("trial_seed") or {}
    with st.expander("دليل التجربة: ماذا أجرّب بكل دور؟", icon=":material/map:",
                     expanded=st.session_state.pop("show_guide", False)):
        if seed.get("patients"):
            st.markdown("في مساحتك المرضى الاصطناعيون: " + "، ".join(f"`{m}`" for m in seed["patients"]))
        for role_ar, tip in GUIDE:
            st.markdown(f"- **{role_ar}:** {tip}")
        if seed.get("block_steps"):
            st.markdown("**سيناريو المنع: لماذا لا يستطيع الممرض توثيق «أُعطيت»؟**")
            st.markdown("\n".join(f"{i}. {t}" for i, t in enumerate(seed["block_steps"], 1)))
        for prob in seed.get("problems", []):
            st.warning("لم يكتمل جزء من السيناريوهات: " + prob, icon=":material/warning:")

if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"), icon=":material/check_circle:")

if page in insights.pages_for(session.role):
    insights.render(UI(ctx=ctx, cfg=cfg, session=session), page)
else:
    module.render(UI(ctx=ctx, cfg=cfg, session=session), page)
disclaimer()
