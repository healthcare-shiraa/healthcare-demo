"""نظام التصميم: الألوان، الأنماط، والمكونات المرئية المشتركة.

مبادئ مأخوذة من إرشادات قابلية استخدام السجلات الصحية الإلكترونية:
- شريط تعريف المريض ثابت في أعلى كل شاشة سريرية، والحساسية فيه بارزة.
- التنبيهات مرتبة حسب الخطورة، وتذكر العنصر المسبب والإجراء المطلوب.
- اللون لا يحمل المعنى وحده: كل حالة لها نص وأيقونة.
كل النصوص القادمة من البيانات تُهرَّب (html.escape) قبل إدراجها.
"""
from __future__ import annotations

import html

import streamlit as st
from hc.i18n import tr
from hc.i18n import TrDict

TONES = {
    "critical": ("#B42318", "#FEF3F2", "#FDA29B"),
    "warning": ("#B54708", "#FFFAEB", "#FEC84B"),
    "success": ("#067647", "#ECFDF3", "#75E0A7"),
    "info": ("#175CD3", "#EFF8FF", "#84CAFF"),
    "neutral": ("#344054", "#F2F4F7", "#D0D5DD"),
    "brand": ("#0E6E74", "#E6F4F4", "#7CC4C2"),
}

ICONS = {  # أيقونات SVG بسيطة (رسم أصلي)
    "alert": '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4"/><circle cx="12" cy="17" r=".6"/>',
    "check": '<path d="m5 12 5 5 9-10"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><circle cx="12" cy="7.5" r=".6"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 5-6 8-6s6.5 2 8 6"/>',
    "pill": '<rect x="3" y="8" width="18" height="8" rx="4" transform="rotate(-35 12 12)"/><path d="m9 9 6 6" transform="rotate(0)"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "shield": '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6l-8-3Z"/>',
    "block": '<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
    "flask": '<path d="M9 3h6M10 3v6L4 19a1.5 1.5 0 0 0 1.3 2h13.4a1.5 1.5 0 0 0 1.3-2L14 9V3"/>',
    "idcard": '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/>'
              '<path d="M6 16c.6-1.4 1.8-2 3-2s2.4.6 3 2M14 10h4M14 13h3"/>',
    "steth": '<path d="M6 3v5a4 4 0 0 0 8 0V3"/><path d="M10 12v3a5 5 0 0 0 10 0v-2"/><circle cx="20" cy="11" r="2"/>',
    "syringe": '<path d="m18 2 4 4M17 7l3-3M19 9 8.7 19.3a2.4 2.4 0 0 1-3.4 0l-.6-.6a2.4 2.4 0 0 1 0-3.4L15 5'
               'M9 11l4 4M5 19l-3 3M14 4l6 6"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
}


def icon(name: str, size: int = 18, color: str = "currentColor") -> str:
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="{color}" '
            f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            f'{ICONS[name]}</svg>')


def logo(size: int = 34) -> str:
    return LOGO.replace('width="34" height="34"', f'width="{size}" height="{size}"', 1)


LOGO = ('<svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">'
        '<rect width="34" height="34" rx="9" fill="#5CC8C2"/>'
        '<path d="M14 7h6v7h7v6h-7v7h-6v-7H7v-6h7z" fill="#0F2A3A"/>'
        '<path d="M5 24h6l2-3 3 6 3-9 2 6h8" fill="none" stroke="#FFFFFF" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" opacity=".9"/></svg>')

CSS = """
<style>
:root { --ink:#0F1B2D; --muted:#5B6B7F; --line:#E2E8F0; --bg:#F4F6F9; --brand:#0E6E74; }
html, body, [data-testid="stAppViewContainer"], [data-testid="stSidebar"], .stMarkdown, .stRadio,
.stTextInput, .stSelectbox, .stNumberInput, .stDateInput, .stTimeInput, .stTextArea, .stMultiSelect,
.stCheckbox { direction: __DIR__; text-align: __START__; }
[data-testid="stMarkdownContainer"] { text-align: __START__; }
input, textarea { direction: __DIR__; text-align: __START__; }
/* الأرقام والأوقات والتواريخ تُقرأ من اليسار لليمين حتى لا تنعكس (17:53 لا 53:17) */
[data-testid="stTimeInput"] > div:not([data-testid="stWidgetLabel"]), [data-testid="stDateInput"] > div:not([data-testid="stWidgetLabel"]),
[data-testid="stTimeInputTimeDisplay"], [data-testid="stNumberInput"] input { direction: ltr; }
[data-testid="stHeader"] { background: transparent; height: 0; }
footer, [data-testid="stStatusWidget"], [data-testid="stDecoration"] { display: none !important; }
.block-container { padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1280px; }

/* الشريط الجانبي */
[data-testid="stSidebar"] .stRadio > div { gap: 2px; }
[data-testid="stSidebar"] .stRadio label { width: 100%; padding: 9px 12px; border-radius: 8px; margin: 0;
  transition: background .15s; cursor: pointer; }
[data-testid="stSidebar"] .stRadio label:hover { background: rgba(255,255,255,.06); }
[data-testid="stSidebar"] .stRadio label:has(input:checked) { background: #16384C; box-shadow: inset __INSET__ 0 0 #5CC8C2; }
[data-testid="stSidebar"] [data-testid="stRadioOption"] > div > div:first-child { display: none; }
[data-testid="stToolbar"], [data-testid="stMainMenu"] { display: none !important; }
[data-testid="stSidebar"] hr { border-color: #1F4A62; }

.hc-brand { display:flex; align-items:center; gap:10px; margin: 4px 0 18px; }
.hc-brand b { font-size: 18px; color:#fff; letter-spacing:.2px; }
.hc-brand small { display:block; color:#9DB7C6; font-size:12px; }
.hc-user { display:flex; gap:10px; align-items:center; background:#16384C; border:1px solid #1F4A62;
  padding:10px 12px; border-radius:10px; margin-bottom:14px; }
.hc-avatar { width:36px; height:36px; border-radius:50%; display:flex; align-items:center; justify-content:center;
  font-weight:700; background:#5CC8C2; color:#0F2A3A; flex: 0 0 36px; }
.hc-user .n { color:#fff; font-weight:600; font-size:14px; line-height:1.3; }
.hc-user .r { color:#9DB7C6; font-size:12px; }
.hc-navlabel { color:#7FA0B3; font-size:11px; font-weight:600; letter-spacing:.6px; margin:6px 4px; }

/* العناوين والبطاقات */
.hc-page { display:flex; justify-content:space-between; align-items:flex-end; gap:16px; margin-bottom: 14px; }
.hc-page h1 { font-size: 24px; margin:0; color:var(--ink); font-weight:700; }
.hc-page p { margin:4px 0 0; color:var(--muted); font-size:14px; }
.hc-card { background:#fff; border:1px solid var(--line); border-radius:12px; padding:16px 18px; margin-bottom:12px; }
.hc-card h3 { font-size:16px; margin:0 0 10px; color:var(--ink); display:flex; align-items:center; gap:8px; }
.hc-section { font-size:15px; font-weight:700; color:var(--ink); margin: 18px 0 8px; display:flex; gap:8px; align-items:center; }
.hc-ai { border:1px solid #84CAFF; background:#EFF8FF; border-radius:12px; padding:10px 14px; margin:4px 0 12px; }
.hc-ai.fb { border-color:#FEC84B; background:#FFFAEB; }
.hc-ai .lb { display:flex; gap:6px; align-items:flex-start; font-size:12.5px; color:#175CD3; font-weight:600; margin-bottom:6px; }
.hc-ai.fb .lb { color:#B54708; }
.hc-ai .tx { white-space:pre-line; color:var(--ink); font-size:14px; line-height:1.75; }
.hc-bars { background:#fff; border:1px solid var(--line, #E4E7EC); border-radius:12px; padding:12px 14px; margin:6px 0 12px; }
.hc-bars .h { font-weight:600; color:var(--ink); margin-bottom:8px; font-size:14.5px; }
.hc-bars .r { display:grid; grid-template-columns: minmax(110px, 38%) 1fr 34px; align-items:center; gap:10px; margin:6px 0; }
.hc-bars .l { color:var(--ink); font-size:13.5px; line-height:1.3; }
.hc-bars .t { background:#F2F4F7; border-radius:6px; height:14px; overflow:hidden; display:block; }
.hc-bars .f { display:block; height:100%; border-radius:6px; }
.hc-bars b { font-variant-numeric: tabular-nums; color:var(--ink); text-align:__END__; }
.hc-kv { display:grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 10px 18px; }
.hc-kv div span { display:block; color:var(--muted); font-size:12px; }
.hc-kv div b { color:var(--ink); font-size:14.5px; font-weight:600; }
.hc-muted { color: var(--muted); font-size: 13px; }

.hc-kpis { display:grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap:12px; margin-bottom: 14px; }
.hc-kpi { background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 16px; position:relative; overflow:hidden; }
.hc-kpi:before { content:""; position:absolute; inset-inline-start:0; top:0; bottom:0; width:4px; background: var(--accent); }
.hc-kpi .v { font-size:28px; font-weight:700; color:var(--ink); line-height:1.1; }
.hc-kpi .l { color:var(--muted); font-size:13px; margin-top:4px; }

/* الشارات */
.hc-chip { display:inline-flex; align-items:center; gap:5px; padding:3px 10px; border-radius:999px; font-size:12.5px;
  font-weight:600; border:1px solid; white-space:nowrap; }

/* شريط المريض */
.hc-banner { display:flex; flex-wrap:wrap; align-items:center; gap:14px 22px; background:#fff; border:1px solid var(--line);
  border-inline-start:5px solid var(--brand); border-radius:12px; padding:12px 16px; margin-bottom:14px; }
.hc-banner .who { display:flex; gap:12px; align-items:center; min-width: 220px; }
.hc-banner .who .nm { font-size:17px; font-weight:700; color:var(--ink); }
.hc-banner .meta { display:flex; gap:18px; color:var(--muted); font-size:13px; }
.hc-banner .meta b { color:var(--ink); font-weight:600; margin-inline-start:4px; }
.hc-banner .alg { margin-inline-start:auto; }

/* التنبيهات */
.hc-alert { border:1px solid var(--bd); background: var(--bg2); border-inline-start: 5px solid var(--fg);
  border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; }
.hc-alert .hd { display:flex; gap:8px; align-items:center; color: var(--fg); font-weight:700; font-size:14.5px; flex-wrap:wrap; }
.hc-alert .bd { color: var(--ink); margin-top: 6px; font-size:14px; }
.hc-alert .ft { color: var(--muted); margin-top: 6px; font-size:12.5px; }

.hc-env { display:flex; gap:10px; align-items:center; background:#FFFAEB; border:1px solid #FEC84B; color:#93370D;
  padding:8px 14px; border-radius:10px; font-size:13.5px; margin-bottom: 12px; font-weight:500; }
.hc-disclaimer { color:#5B6B7F; font-size:12px; text-align:center; margin-top: 26px; }

/* الجدول الزمني للجرعات */
.hc-doses { display:flex; flex-wrap:wrap; gap:8px; }
.hc-dose { border:1px solid var(--bd); background: var(--bg2); color: var(--fg); border-radius:10px; padding:8px 10px;
  min-width: 128px; font-size:12.5px; }
.hc-dose b { display:block; font-size:13.5px; color: var(--ink); }

/* شاشة الدخول */
.hc-login-hero { text-align:center; margin: 3vh 0 16px; }
.hc-login-hero h1 { font-size: 28px; margin: 10px 0 2px; color: var(--ink); }
.hc-login-hero p { color: var(--muted); margin: 0; }
.hc-try-intro { margin: 6px 0 12px; }
.hc-try-intro h2 { font-size: 18px; margin: 0 0 4px; color: var(--ink); }
.hc-try-intro p { color: var(--muted); font-size: 13.5px; margin: 0; }
.hc-role { background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 14px 10px;
  display:flex; gap:12px; align-items:flex-start; min-height: 92px; }
.hc-role .ic { flex: 0 0 42px; height:42px; border-radius:11px; background:#E6F4F4; display:flex;
  align-items:center; justify-content:center; }
.hc-role b { display:block; color: var(--ink); font-size:15px; margin-bottom:2px; }
.hc-role span { color: var(--muted); font-size:13px; line-height:1.5; }
/* بطاقات الأدوار في صفحة الدخول: البطاقة والزر في إطار واحد */
[class*="st-key-hc_rolecard_"] { background:#fff; border:1px solid var(--line); border-radius:12px; padding:14px 14px 12px; }
[class*="st-key-hc_rolecard_"] .hc-role { border:0; padding:0; min-height: 70px; background:transparent; }

/* الشريط العلوي */
.st-key-hc_topbar { background:#fff; border:1px solid var(--line); border-radius:12px; padding:10px 14px 8px;
  margin-bottom: 10px; box-shadow: 0 1px 2px rgba(15,27,45,.04); }
.hc-top-who { display:flex; align-items:center; gap:10px; }
.hc-top-who .nm { font-weight:700; color:var(--ink); font-size:15px; line-height:1.3; }
.hc-top-who .rl { color:var(--muted); font-size:13px; display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.hc-top-who .hc-trial-chip { margin-top:0; }
.hc-top-note { color:#93370D; font-size:12px; margin-top:4px; }

/* التنقل بين الأقسام: أزرار واضحة في أعلى المحتوى (تظهر على الجوال) */
.st-key-hc_nav { margin: 4px 0 10px; }
.st-key-hc_nav [role="radiogroup"] { gap: 6px; flex-wrap: wrap; }
.st-key-hc_nav [role="radiogroup"] label { background:#fff; border:1px solid var(--line); border-radius:999px;
  padding: 6px 16px; margin:0; cursor:pointer; transition: background .15s, border-color .15s; }
.st-key-hc_nav [role="radiogroup"] label:hover { border-color:#7CC4C2; }
.st-key-hc_nav [role="radiogroup"] label:has(input:checked) { background:#0E6E74; border-color:#0E6E74; }
.st-key-hc_nav [role="radiogroup"] label:has(input:checked) p { color:#fff; font-weight:600; }
.st-key-hc_nav [data-testid="stRadioOption"] > div > div:first-child,
.st-key-hc_nav label > div:first-child:not(:only-child) { display:none; }

/* الشاشات الصغيرة */
/* حتى 768px يطوي Streamlit الشريط الجانبي بعرض صفر، لكن محتواه يظهر فوق الصفحة في اتجاه RTL
   (شريط داكن وخط عمودي يغطيان النص ويعترضان اللمس). كل ما فيه موجود في الشريط العلوي، فنخفيه في هذا النطاق.
   من 769px يظهر الشريط الجانبي مفتوحًا بشكل طبيعي. */
@media (max-width: 768px) {
  [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], [data-testid="stExpandSidebarButton"],
  [data-testid="stSidebarCollapseButton"] { display: none !important; }
}

/* الهاتف والجهاز اللوحي: أهداف لمس لا تقل عن نحو 44px */
@media (max-width: 1024px) {
  .stButton > button, .stFormSubmitButton > button, [data-testid="stPopover"] button,
  [data-testid="stDownloadButton"] button { min-height: 44px; }
  .st-key-hc_nav [role="radiogroup"] label { min-height: 44px; display: flex; align-items: center; }
  [data-baseweb="input"], [data-baseweb="select"] > div, [data-baseweb="base-input"] { min-height: 44px; }
  /* Streamlit 1.67: المحددات أعلاه لا تطابق أي عنصر؛ هذه هي الإطارات المرئية الفعلية للحقول والقوائم */
  [data-testid="stTextInputRootElement"], [data-testid="stNumberInputContainer"],
  [data-testid="stDateInputField"], [data-testid="stTimeInputTimeDisplay"],
  [data-testid="stSelectbox"] .react-aria-ComboBox > div,
  [data-testid="stMultiSelect"] .react-aria-ComboBox > div { min-height: 44px; }
  /* الحقل الداخلي يملأ الإطار، فتكون مساحة النقر كلها 44px لا الإطار المرئي فقط */
  [data-testid="stTextInputRootElement"] input, [data-testid="stNumberInputContainer"] input { min-height: 42px; }
  /* زر عليه تلميح (help) يُلفّ في عنصر إضافي على الهاتف فلا يطابقه «.stButton > button» (مثل «تبديل الحساب») */
  .stButton button { min-height: 44px; }
  [data-testid="stCheckbox"] label, [data-testid="stRadio"]:not(.st-key-hc_nav *) [data-testid="stRadioOption"] {
    min-height: 44px; display: flex; align-items: center; }
  /* أزرار التصفية (مثل «وصفاتي»)، وأزرار زيادة/إنقاص الأرقام، وأيقونة المساعدة */
  [data-testid="stButtonGroup"] button { min-height: 44px; }
  [data-testid="stNumberInputStepDown"], [data-testid="stNumberInputStepUp"] { min-height: 44px; min-width: 44px; }
  [data-testid="stTooltipHoverTarget"] button { min-width: 44px; min-height: 44px; display: inline-flex;
    align-items: center; justify-content: center; }
  /* شريط أدوات الجدول (تكبير/بحث/تنزيل) يظهر فوق إطار الجدول بنحو 43px؛ نترك له مسافة حتى لا يغطي ما فوقه */
  [data-testid="stElementContainer"]:has([data-testid="stDataFrame"]) { margin-top: 3rem; }
}

.hc-pt-row { line-height: 1.7; }
.hc-pt-row .hc-chip { margin-top: 4px; }

@media (max-width: 640px) {
  .block-container { padding-left: .8rem; padding-right: .8rem; padding-top: .8rem; }
  .hc-page { flex-direction: column; align-items: flex-start; }
  .hc-page h1 { font-size: 20px; }
  .hc-kpis { grid-template-columns: repeat(2, 1fr); }
  .hc-kpi .v { font-size: 22px; }
  .hc-banner { gap: 8px 14px; }
  .st-key-hc_nav [role="radiogroup"] label { padding: 5px 12px; }
}

.hc-trial-chip { display:inline-block; margin-top:8px; font-size:12px; color:#B54708; background:#FFFAEB;
  border:1px solid #FEC84B; border-radius:999px; padding:2px 10px; }

div[data-testid="stForm"] { background:#fff; border:1px solid var(--line); border-radius:12px; padding: 18px 18px 8px; }
.stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] { font-weight:600; }
[data-testid="stExpander"] details { background:#fff; border-radius:10px; }
</style>
"""


CSS_DIR = {  # القيم الفيزيائية الوحيدة التي تتغير بين RTL وLTR؛ الألوان والخطوط كما هي
    "ar": {"__DIR__": "rtl", "__START__": "right", "__END__": "left", "__INSET__": "-3px"},
    "en": {"__DIR__": "ltr", "__START__": "left", "__END__": "right", "__INSET__": "3px"},
}


def css_for(lang: str) -> str:
    out = CSS
    for k, v in CSS_DIR["en" if lang == "en" else "ar"].items():
        out = out.replace(k, v)
    return out


def inject_css(lang: str | None = None) -> None:
    from hc.i18n import get_lang
    st.markdown(css_for(lang or get_lang()), unsafe_allow_html=True)


def e(v) -> str:
    return html.escape("" if v is None else str(v))


def chip(text_: str, tone: str = "neutral", ic: str | None = None) -> str:
    fg, bg, bd = TONES[tone]
    i = icon(ic, 14, fg) if ic else ""
    return f'<span class="hc-chip" style="color:{fg};background:{bg};border-color:{bd}">{i}{e(text_)}</span>'


def page_header(title: str, subtitle: str = "", right_html: str = "") -> None:
    st.markdown(f'<div class="hc-page"><div><h1>{e(title)}</h1>'
                f'{"<p>" + e(subtitle) + "</p>" if subtitle else ""}</div><div>{right_html}</div></div>',
                unsafe_allow_html=True)


def section(title: str, ic: str | None = None) -> None:
    st.markdown(f'<div class="hc-section">{icon(ic, 18, "#0E6E74") if ic else ""}{e(title)}</div>',
                unsafe_allow_html=True)


def kpis(items: list[tuple[str, object, str]]) -> None:
    """items: (التسمية، القيمة، النغمة)"""
    cells = "".join(f'<div class="hc-kpi" style="--accent:{TONES[t][0]}"><div class="v">{e(v)}</div>'
                    f'<div class="l">{e(lbl)}</div></div>' for lbl, v, t in items)
    st.markdown(f'<div class="hc-kpis">{cells}</div>', unsafe_allow_html=True)


def kv(items: list[tuple[str, object]]) -> str:
    return '<div class="hc-kv">' + "".join(f"<div><span>{e(k)}</span><b>{e(v)}</b></div>" for k, v in items) + "</div>"


def card(title: str, body_html: str, ic: str | None = None) -> None:
    st.markdown(f'<div class="hc-card"><h3>{icon(ic, 18, "#0E6E74") if ic else ""}{e(title)}</h3>{body_html}</div>',
                unsafe_allow_html=True)


def initials(name: str) -> str:
    letters = [next((ch for ch in part if ch.isalpha()), "") for part in (name or "").split()]
    letters = [x for x in letters if x]
    return "".join(letters[:2]) or tr('؟')


ALLERGY_LABEL = TrDict({"not_recorded": "لم تُسجَّل بيانات الحساسية", "none_known": "لا توجد حساسية معروفة"})


def allergy_chip(status: str, allergies: list[str] | None = None) -> str:
    if status == "has_allergies":
        return chip(tr('حساسية: ') + tr('، ').join(allergies or []), "critical", "alert")
    if status == "none_known":
        return chip(ALLERGY_LABEL[status], "success", "check")
    return chip(ALLERGY_LABEL["not_recorded"], "warning", "alert")


def patient_banner(p: dict, allergies: list[str] | None = None) -> None:
    st.markdown(
        tr('<div class="hc-banner"><div class="who"><div class="hc-avatar" style="background:#E6F4F4;color:#0E6E74">{e}</div><div><div class="nm">{full_name}</div><div class="hc-muted">مريض بالغ · بيانات اصطناعية</div></div></div><div class="meta"><span>رقم المريض<b>{mrn}</b></span><span>العمر<b>{age}</b></span></div><div class="alg">{allergy_chip}</div></div>', e=e(initials(p['full_name'])), full_name=e(p['full_name']), mrn=e(p['mrn']), age=e(p['age']), allergy_chip=allergy_chip(p['allergy_status'], allergies)),
        unsafe_allow_html=True)


def alert_box(tone: str, title: str, body: str = "", foot: str = "", ic: str = "alert") -> None:
    fg, bg, bd = TONES[tone]
    st.markdown(f'<div class="hc-alert" style="--fg:{fg};--bg2:{bg};--bd:{bd}"><div class="hd">{icon(ic, 18, fg)}'
                f'{e(title)}</div>{"<div class=bd>" + e(body) + "</div>" if body else ""}'
                f'{"<div class=ft>" + e(foot) + "</div>" if foot else ""}</div>', unsafe_allow_html=True)


ILLUSTRATIVE_WARNING = ("نسخة عرض توضيحية — القواعد والأدوية والإعدادات تجريبية وغير معتمدة سريريًا، "
                        "والبيانات اصطناعية فقط. لا يُستخدم هذا الموقع لاتخاذ أي قرار علاجي حقيقي.")


def env_banner(env: str, synthetic: bool, kind: str | None = None) -> None:
    if kind == "illustrative" or (env == "demo" and synthetic):
        st.markdown(f'<div class="hc-env" style="background:#FEF3F2;border-color:#FDA29B;color:#912018">'
                    f'{icon("alert", 18, "#B42318")}{ILLUSTRATIVE_WARNING}</div>', unsafe_allow_html=True)
    elif env == "test" or synthetic:
        st.markdown(tr('<div class="hc-env">{icon}بيئة اختبار — القواعد والأدوية والإعدادات الحالية وهمية لاختبار آليات النظام، وليست معتمدة سريريًا.</div>', icon=icon('flask', 18, '#B54708')), unsafe_allow_html=True)
    elif env == "demo":
        st.markdown(tr('<div class="hc-env">{icon}نموذج أولي تعليمي — بيانات اصطناعية فقط، ولا يُستخدم لاتخاذ قرارات علاجية حقيقية.</div>', icon=icon('info', 18, '#B54708')), unsafe_allow_html=True)


def disclaimer() -> None:
    st.markdown(tr('<div class="hc-disclaimer">نموذج أولي تعليمي · بيانات اصطناعية فقط · ليس نظامًا سريريًا معتمدًا · الذكاء الاصطناعي يشرح التنبيهات فقط ولا يتخذ أي قرار</div>'), unsafe_allow_html=True)


def empty(text_: str) -> None:
    st.markdown(f'<div class="hc-card" style="text-align:center;color:#5B6B7F">{icon("info", 22, "#98A2B3")}'
                f'<div style="margin-top:6px">{e(text_)}</div></div>', unsafe_allow_html=True)
