"""نظام الترجمة المركزي (العربية افتراضيًا، والإنجليزية لغة ثانية).

النمط مثل gettext: النص العربي الأصلي هو المفتاح (msgid)، والترجمة الإنجليزية في مكان واحد فقط
(hc/i18n_en.py). لا تتكرر الترجمات في ملفات الواجهة؛ الواجهة تستدعي tr() فقط.

- tr(msgid, **kw): يعيد النص بلغة الجلسة الحالية. القوالب تستخدم {name} وتُملأ بالمعاملات المسماة.
  إن لم توجد ترجمة إنجليزية يعاد النص العربي (اختبار آلي يمنع ذلك في الواجهة).
- Msg(msgid, **kw): نص عربي كامل (str) يحمل قالبه ومعاملاته. يُستخدم في رسائل الخادم التي تُحفظ في
  سجل التدقيق: السجل يبقى بالعربية دائمًا كما كان، والواجهة تترجمه عند العرض فقط عبر tr().
- اللغة لكل جلسة: ContextVar يضبطه app.py في بداية كل تشغيل للصفحة. الكود خارج Streamlit
  (الاختبارات والأدوات) يعمل بالعربية افتراضيًا.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

LANGS = ("ar", "en")
DEFAULT_LANG = "ar"
LANG_NAMES = {"ar": "العربية", "en": "English"}

_lang: ContextVar[str] = ContextVar("hc_lang", default=DEFAULT_LANG)


def normalize(lang: Any) -> str:
    v = str(lang or "").strip().lower()[:2]
    return v if v in LANGS else DEFAULT_LANG


def set_lang(lang: Any) -> str:
    v = normalize(lang)
    _lang.set(v)
    return v


def get_lang() -> str:
    return _lang.get()


def direction(lang: str | None = None) -> str:
    return "rtl" if (lang or get_lang()) == "ar" else "ltr"


class Msg(str):
    """نص عربي منسَّق يحمل قالبه ومعاملاته، ليُترجم عند العرض دون تغيير ما يُحفظ."""

    msgid: str
    params: dict

    def __new__(cls, msgid: str, **params: Any) -> "Msg":
        obj = super().__new__(cls, msgid.format(**params) if params else msgid)
        obj.msgid = msgid
        obj.params = params
        return obj


SEP_EN = {"، ": ", ", "؛ ": "; ", "، و": ", and "}


class Join(str):
    """قائمة داخل رسالة: قيمتها العربية الفاصل العربي بين العناصر، وتُترجم عناصرها وفاصلها عند العرض."""

    items: tuple
    sep: str

    def __new__(cls, items, sep: str = "، ") -> "Join":
        items = tuple(items)
        obj = super().__new__(cls, sep.join(str(x) for x in items))
        obj.items, obj.sep = items, sep
        return obj


def _catalog() -> dict[str, str]:
    from hc.i18n_en import EN
    return EN


def lookup(msgid: str, lang: str | None = None) -> str | None:
    """الترجمة المخزنة للمفتاح أو None (لا تنسيق)."""
    lang = lang or get_lang()
    if lang == "ar":
        return msgid
    return _catalog().get(msgid)


def tr(msgid: Any, /, **params: Any) -> str:
    """النص بلغة الجلسة. يقبل str عاديًا (مطابقة تامة) أو Msg (قالب + معاملات) أو None."""
    if msgid is None:
        return ""
    if isinstance(msgid, Join):
        sep = msgid.sep if get_lang() == "ar" else SEP_EN.get(msgid.sep, msgid.sep)
        return sep.join(tr(x) for x in msgid.items)
    if isinstance(msgid, Msg):
        params = {**msgid.params, **params}
        msgid = msgid.msgid
    elif not isinstance(msgid, str):
        msgid = str(msgid)
    template = lookup(msgid)
    if template is None:
        template = msgid
    if params:
        # المعاملات النصية تُترجم بالمطابقة التامة (الأسماء والأرقام لا تطابق مفتاحًا فتبقى كما هي)
        params = {k: (tr(v) if isinstance(v, str) else v) for k, v in params.items()}
        try:
            return template.format(**params)
        except (KeyError, IndexError, ValueError):
            return msgid.format(**params)
    return template


def tr_join(items, sep_ar: str = "؛ ", sep_en: str = "; ") -> str:
    """يترجم عناصر قائمة ويصلها بفاصل اللغة الحالية."""
    return (sep_ar if get_lang() == "ar" else sep_en).join(tr(x) for x in items)


class TrDict(dict):
    """قاموس تسميات: القيم تُخزَّن بالعربية (المفاتيح الأصلية) وتُعاد مترجمة عند القراءة.

    يُستخدم لقواميس العرض على مستوى الوحدة (حالات الوصفة، والأدوار، ونتائج التدقيق...) التي تُقيَّم مرة
    واحدة عند الاستيراد، فتبقى صحيحة عند تبديل اللغة دون تعديل مواضع استخدامها.
    """

    def __getitem__(self, key):
        return tr(super().__getitem__(key))

    def get(self, key, default=None):
        v = super().get(key, default)
        return tr(v) if isinstance(v, str) else v

    def values(self):
        return [tr(v) for v in super().values()]

    def items(self):
        return [(k, tr(v)) for k, v in super().items()]

    def raw(self, key):
        """القيمة العربية الأصلية (للبيانات لا للعرض)."""
        return super().__getitem__(key)
