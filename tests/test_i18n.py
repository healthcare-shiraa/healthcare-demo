"""نظام الترجمة (بلا واجهة): tr وMsg وJoin وTrDict، وسلامة الكتالوج الإنجليزي، واتجاه CSS، وبقاء
سجل التدقيق بالعربية حين تكون الواجهة بالإنجليزية."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from conftest import ROOT
from hc.i18n import Join, Msg, TrDict, direction, get_lang, normalize, set_lang, tr, tr_join
from hc.i18n_en import EN

AR = re.compile(r"[؀-ۿ]")
PH = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)")


@pytest.fixture(autouse=True)
def _reset():
    set_lang("ar")
    yield
    set_lang("ar")


def test_I1_default_is_arabic_and_normalize():
    assert get_lang() == "ar" and tr("القسم") == "القسم" and direction() == "rtl"
    for v, want in [("en", "en"), ("EN", "en"), ("en-US", "en"), ("ar", "ar"), ("fr", "ar"), (None, "ar"),
                    ("", "ar"), ("<script>", "ar")]:
        assert normalize(v) == want


def test_I2_switch_both_ways():
    set_lang("en")
    assert tr("القسم") == "Section" and direction() == "ltr"
    set_lang("ar")
    assert tr("القسم") == "القسم" and direction() == "rtl"


def test_I3_template_params_and_param_translation():
    set_lang("en")
    assert tr("البيئة: {env} · التوقيت: {display_tz}", env="test", display_tz="Asia/Aden") == \
        "Environment: test · Time zone: Asia/Aden"
    # المعامل النصي المطابق لمفتاح يُترجم؛ الاسم (بيانات) يبقى كما هو
    assert tr("أنت الآن تعمل بدور {v} داخل مساحة تجربتك نفسها.", v="القسم").startswith("You are now working as Section")
    assert "مريض اصطناعي" in tr("أنت الآن تعمل بدور {v} داخل مساحة تجربتك نفسها.", v="مريض اصطناعي")


def test_I4_msg_keeps_arabic_value_and_translates_on_display():
    m = Msg("أنت الآن تعمل بدور {v} داخل مساحة تجربتك نفسها.", v="القسم")
    assert isinstance(m, str) and str(m) == "أنت الآن تعمل بدور القسم داخل مساحة تجربتك نفسها."
    set_lang("en")
    assert str(m) == "أنت الآن تعمل بدور القسم داخل مساحة تجربتك نفسها."   # القيمة المحفوظة لا تتغير
    assert tr(m) == "You are now working as Section inside your same trial space."


def test_I5_join_and_tr_join_and_trdict():
    j = Join(["القسم", "اسم المستخدم"])
    assert str(j) == "القسم، اسم المستخدم" and tr(j) == "القسم، اسم المستخدم"
    d = TrDict({"a": "القسم"})
    set_lang("en")
    assert tr(j) == "Section, Username" and tr_join(["القسم", "اسم المستخدم"]) == "Section; Username"
    assert d["a"] == "Section" and d.get("a") == "Section" and d.raw("a") == "القسم"
    assert list(d.values()) == ["Section"] and d.items() == [("a", "Section")]
    assert tr(None) == "" and tr("نص بلا ترجمة") == "نص بلا ترجمة"


def test_I6_catalog_entries_keep_placeholders_and_html_tags():
    bad = []
    for k, v in EN.items():
        if not isinstance(v, str) or not v.strip():
            bad.append((k, "empty"))
        elif sorted(PH.findall(k)) != sorted(PH.findall(v)):
            bad.append((k, "placeholders"))
        elif sorted(TAG.findall(k)) != sorted(TAG.findall(v)):
            bad.append((k, "tags"))
    assert not bad, bad[:10]


def test_I7_english_values_have_no_arabic_except_names_inside_guides():
    from hc.trial import SYNTHETIC_NAMES
    allowed = {w for n in SYNTHETIC_NAMES for w in re.findall(r"[؀-ۿ]+", n)} | {"العربية", "اصطناعي"}
    leftover = {}
    for k, v in EN.items():
        words = set(re.findall(r"[؀-ۿ]+", v)) - allowed
        if words:
            leftover[k[:40]] = words
    assert not leftover, leftover


def _literals():
    """كل نص عربي حرفي يمر عبر tr() أو Msg() أو TrDict({...}) في الكود (مصدر الكتالوج)."""
    files = [ROOT / "app.py", *sorted((ROOT / "hc").rglob("*.py"))]
    out = []
    for f in files:
        if f.name in ("i18n_en.py",):
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("tr", "Msg") and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                out.append((f.name, node.args[0].value))
            elif name == "TrDict" and node.args and isinstance(node.args[0], ast.Dict):
                for v in node.args[0].values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        out.append((f.name, v.value))
    return [(f, s) for f, s in out if AR.search(s)]


def test_I8_every_translated_literal_in_code_has_an_english_entry():
    lits = _literals()
    assert len(lits) > 500                                   # الفحص يرى الكود فعلًا
    missing = sorted({(f, s[:60]) for f, s in lits if s not in EN})
    assert not missing, missing[:15]


def test_I9_illustrative_rule_texts_and_reference_vocab_are_translated(tmp_path):
    """نصوص القواعد التوضيحية تُترجم (قرار الفريق)؛ أسماء الأدوية والحساسيات الاصطناعية تبقى بيانات."""
    from sqlalchemy import text

    from conftest import make_sqlite_db
    db = make_sqlite_db(tmp_path)
    db.setup_cycle()
    with db.admin.engine.connect() as c:
        rows = [dict(r._mapping) for t in ("rule_versions", "rule_conditions", "rule_resolution_requirements",
                                            "ruleset_versions")
                for r in c.execute(text(f"SELECT * FROM {t}"))]
    assert rows
    names = set()
    with db.admin.engine.connect() as c:
        for t in ("medications", "allergens"):
            names |= {r[0] for r in c.execute(text(f"SELECT name FROM {t}"))}
    set_lang("en")
    untranslated, checked = [], 0
    for r in rows:
        for col, v in r.items():
            if isinstance(v, str) and AR.search(v) and v not in names and not v.startswith("{"):
                checked += 1
                if AR.search(tr(v)):
                    untranslated.append((r.get("code"), col, v[:50]))
    assert checked >= 7 and not untranslated, (checked, untranslated[:10])


def test_I10_css_direction_per_language():
    from hc.ui.theme import css_for
    ar, en = css_for("ar"), css_for("en")
    assert "__DIR__" not in ar and "__START__" not in en and "__INSET__" not in en
    assert ar.count("direction: rtl") == 2 and "direction: rtl" not in en
    assert en.count("direction: ltr") == ar.count("direction: ltr") + 2   # الأرقام والأوقات LTR في اللغتين
    # الهوية البصرية نفسها: الخطوط والألوان لا تتغير بين اللغتين
    for token in re.findall(r"#[0-9A-Fa-f]{6}|font-family:[^;]+", ar):
        assert token in en


def test_I11_audit_stays_arabic_when_ui_is_english(tmp_path):
    from sqlalchemy import text

    from conftest import make_sqlite_db
    from hc import patients as P
    from hc.errors import ValidationFailed
    db = make_sqlite_db(tmp_path)
    sess = db.session("reg1", "registration")
    set_lang("en")
    with pytest.raises(ValidationFailed) as ei:
        P.create_patient(db.app, sess, full_name="مريض قاصر", age=16, allergy_status="none_known")
    shown, stored = tr(ei.value.message), str(ei.value.message)
    assert AR.search(stored) and not AR.search(shown) and "18" in shown   # العرض إنجليزي، والأصل عربي
    with db.admin.engine.connect() as c:
        details = " ".join(r[0] or "" for r in c.execute(text(
            "SELECT details FROM audit_log WHERE action = 'patient.create'")))
    assert stored in details or AR.search(details)
    assert shown not in details                                # لا يُحفظ النص الإنجليزي في السجل
