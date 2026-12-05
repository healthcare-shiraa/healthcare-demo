"""أداة فحص الواجهة الإنجليزية: تجمع كل نص تعرضه الصفحة (عناوين، أزرار، حقول، خيارات، تلميحات، جداول)
وتستخرج ما بقي فيه من حروف عربية. تستخدمها اختبارات tests/test_i18n_ui.py.

ما يُستثنى عمدًا (بيانات لا واجهة، بقرار موثق): أسماء المرضى والأدوية والحساسيات الاصطناعية، وأسماء
مستخدمي الفريق، والنص الحر الذي يكتبه المستخدم، ورسائل الخادم المحفوظة كما سُجّلت في سجل التدقيق.
"""
from __future__ import annotations

import json
import re

from google.protobuf.json_format import MessageToDict

AR = re.compile(r"[؀-ۿ][؀-ۿً-ٰٟ\s\-ـ،؛()0-9٠-٩]*")


def _strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("data", "arrowData", "styler", "id", "formId", "key"):
                continue
            _strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out)


def rendered_text(at) -> list[str]:
    out: list[str] = []

    def walk(node):
        proto = getattr(node, "proto", None)
        if proto is not None:
            try:
                _strings(MessageToDict(proto), out)
            except Exception:  # noqa: BLE001
                pass
        has_options = getattr(node, "options", None) is not None
        for attr in ("label", "value", "help", "placeholder", "options"):
            if attr == "value" and has_options:
                continue  # القيمة الداخلية لعناصر الاختيار مفتاح لا يُعرض؛ المعروض هو options
            try:
                v = getattr(node, attr, None)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, (list, tuple)):
                out.extend(str(x) for x in v if isinstance(x, str))
        children = getattr(node, "children", None)
        if isinstance(children, dict):
            for c in children.values():
                walk(c)

    walk(at.main)
    walk(at.sidebar)
    for df in at.dataframe:
        try:
            frame = df.value
            out.extend(str(c) for c in frame.columns)
            for row in frame.astype(str).values.tolist():
                out.extend(row)
        except Exception:  # noqa: BLE001
            pass
    return out


def data_whitelist(db) -> set[str]:
    """القيم العربية المسموح ظهورها في الواجهة الإنجليزية لأنها بيانات: أسماء من قاعدة البيانات والقوائم."""
    from sqlalchemy import text

    from hc.trial import SYNTHETIC_NAMES
    names = set(SYNTHETIC_NAMES)
    q = {"patients": "full_name", "medications": "name", "allergens": "name", "users": "full_name"}
    with db.admin.engine.connect() as c:
        for t, col in q.items():
            names |= {r[0] for r in c.execute(text(f"SELECT {col} FROM {t}"))}
    from hc.ui.theme import initials
    names = {n for n in names if not n.startswith("زائر تجريبي")}  # أسماء حسابات التجربة تسميات أدوار تُترجم
    out = set()
    for n in names:
        out.add(n)
        out.add(n.replace(" (اصطناعي)", ""))
        out.add(initials(n))  # الأحرف الأولى في صورة المريض الرمزية مشتقة من اسمه الاصطناعي
    return out


def arabic_leftovers(strings: list[str], whitelist: set[str]) -> list[str]:
    """مقاطع عربية لا تتكون بالكامل من كلمات بيانات مسموحة (أسماء من قاعدة البيانات، واسم «العربية» في زر اللغة)."""
    ok_tokens = {"العربية", "اصطناعي"}
    for w in whitelist:
        ok_tokens |= set(re.findall(r"[\u0600-\u06FF\u064B-\u065F\u0670\-ـ0-9٠-٩]+", w))
    bad = []
    for s in strings:
        t = re.sub(r"<style>.*?</style>", " ", s, flags=re.S)
        t = re.sub(r"/\*.*?\*/", " ", t, flags=re.S)  # تعليقات CSS لا تُعرض
        for m in AR.finditer(t):
            frag = m.group(0).strip(" -ـ،؛()0123456789٠١٢٣٤٥٦٧٨٩")
            if not frag or not re.search(r"[\u0600-\u06FF]", frag):
                continue
            tokens = re.findall(r"[\u0600-\u06FF\u064B-\u065F\u0670\-ـ0-9٠-٩]+", frag)
            if all(tok.strip("-ـ") in ok_tokens or tok in ok_tokens for tok in tokens):
                continue
            bad.append(frag)
    return sorted(set(bad))


def dump(path, at, extra=None):
    json.dump({"strings": rendered_text(at), **(extra or {})}, open(path, "w", encoding="utf-8"), ensure_ascii=False)


def align_widgets(at, lang: str = "en") -> None:
    """AppTest يحسب نص العرض بـ str() لا بدالة format_func في التطبيق. حين تكون القيمة الداخلية مفتاحًا
    عربيًا والعرض مترجمًا، نعطيه دالة الترجمة نفسها (format_func=tr) قبل كل تشغيل. في المتصفح الحقيقي
    يعمل الاختيار بالفهرس فلا تحتاج الواجهة ذلك."""
    from hc.i18n import set_lang, tr
    set_lang(lang)

    def fmt(v):
        return tr(v) if isinstance(v, str) else str(v)
    for kind in ("radio", "selectbox", "multiselect"):
        for w in getattr(at, kind):
            try:
                w.format_func = fmt
            except Exception:  # noqa: BLE001
                pass
