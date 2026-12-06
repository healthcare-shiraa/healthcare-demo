"""DM: مصفوفة الكشف — 14 حالة إيجابية + حالات ضابطة على القواعد التوضيحية السبع (بيانات اصطناعية).

الحالات الإيجابية (14):
  - كل قاعدة تداخل (D-R2..D-R5, D-R7) بالترتيبين: (أ ثم ب) و(ب ثم أ) = 10
  - كل قاعدة حساسية (D-R1, D-R6) بطريقتين: حساسية مسجلة عند التسجيل، وحساسية أُضيفت بتعديل لاحق = 4
الحالات الضابطة: كل دواء منفردًا، حساسية لا تخص الدواء، أزواج بلا قاعدة، وزوج قاعدة بلا تداخل زمني.
المعيار: كل حالة إيجابية تُنتج رمز قاعدتها فقط، وكل حالة ضابطة لا تُنتج أي تنبيه.
"""
import json
from datetime import timedelta

import pytest

from conftest import ROOT, make_sqlite_db
from hc import patients as P
from hc import prescriptions as RX
from hc.db import db_now
from hc.reference import set_policy
from hc.rules import load_ruleset
from hc.timefmt import parse_utc

ILL = json.loads((ROOT / "demo" / "illustrative_ruleset.json").read_text("utf-8"))
ILL_POL = {k: v for k, v in json.loads((ROOT / "demo" / "illustrative_policies.json").read_text("utf-8")).items()
           if not k.startswith("_")}
M = {i: f"دواء-توضيحي-{d}" for i, d in enumerate("١٢٣٤٥", 1)}
AL = {i: f"حساسية-توضيحية-{d}" for i, d in enumerate("١٢٣", 1)}

INTERACTIONS = {"D-R2": (2, 3), "D-R3": (1, 4), "D-R4": (2, 4), "D-R5": (3, 5), "D-R7": (1, 5)}
ALLERGY = {"D-R1": (1, 1), "D-R6": (2, 3)}           # رمز: (حساسية، دواء)

POSITIVE = ([(code, "interaction", (a, b)) for code, (a, b) in INTERACTIONS.items()]
            + [(code, "interaction", (b, a)) for code, (a, b) in INTERACTIONS.items()]
            + [(code, "allergy_at_registration", pair) for code, pair in ALLERGY.items()]
            + [(code, "allergy_added_later", pair) for code, pair in ALLERGY.items()])
CONTROL = ([("single", (m,)) for m in M]
           + [("other_allergy", (2, 1)), ("other_allergy", (1, 3))]          # حساسية لا تخص الدواء
           + [("pair_without_rule", p) for p in ((1, 2), (1, 3), (2, 5), (3, 4), (4, 5))]
           + [("rule_pair_no_overlap", (2, 3))])


@pytest.fixture
def world(tmp_path):
    db = make_sqlite_db(tmp_path, name="demo.db", env="demo")
    for c in (db.admin, db.app):
        c.env, c.allow_illustrative = "demo", True
    load_ruleset(db.admin, ILL, operator="pytest")
    for k, v in ILL_POL.items():
        set_policy(db.admin, operator="pytest", key=k, value=v, synthetic=True)
    ref = db.ref()
    reg, doc = db.session("reg1", "registration"), db.session("doc1", "doctor")
    with db.app.engine.connect() as c:
        start = parse_utc(db_now(c)).replace(second=0, microsecond=0) + timedelta(minutes=5)
    n = iter(range(1000))

    def patient(allergen=None):
        ids = [ref[AL[allergen]]] if allergen else []
        return P.create_patient(db.app, reg, full_name=f"مريض اصطناعي {next(n)}", age=40,
                                allergy_status="has_allergies" if ids else "none_known", allergen_ids=ids)

    def rx(p, med, at=start, days=1):
        return RX.create_prescription(db.app, doc, patient_id=p["id"], medication_id=ref[M[med]], dose="10",
                                      frequency_id=ref["demo-q8h"], start_at=at, duration_days=days)

    def add_allergy_later(p, allergen):
        P.set_allergies(db.app, reg, p["id"], expected_version=p["row_version"],
                        allergy_status="has_allergies", allergen_ids=[ref[AL[allergen]]])

    return patient, rx, add_allergy_later, start


@pytest.mark.parametrize("code,kind,pair", POSITIVE, ids=[f"{c}-{k}-{p}" for c, k, p in POSITIVE])
def test_DM1_positive_cases_detected(world, code, kind, pair):
    patient, rx, add_later, _ = world
    if kind == "interaction":
        p = patient()
        assert rx(p, pair[0])["alerts"] == []
        alerts = rx(p, pair[1])["alerts"]
    else:
        allergen, med = pair
        if kind == "allergy_at_registration":
            p = patient(allergen)
        else:
            p = patient()
            add_later(p, allergen)
        alerts = rx(p, med)["alerts"]
    assert [a["code"] for a in alerts] == [code]
    assert alerts[0]["severity"] == next(r["severity"] for r in ILL["rules"] if r["code"] == code)


@pytest.mark.parametrize("kind,pair", CONTROL, ids=[f"{k}-{p}" for k, p in CONTROL])
def test_DM2_control_cases_raise_no_alert(world, kind, pair):
    patient, rx, _, start = world
    if kind == "single":
        assert rx(patient(), pair[0])["alerts"] == []
    elif kind == "other_allergy":
        allergen, med = pair
        assert rx(patient(allergen), med)["alerts"] == []
    elif kind == "pair_without_rule":
        p = patient()
        assert rx(p, pair[0])["alerts"] == [] and rx(p, pair[1])["alerts"] == []
    else:                                              # D-R2 بلا تداخل زمني (لا lookback لهذه القاعدة)
        p = patient()
        assert rx(p, pair[0], at=start, days=1)["alerts"] == []
        assert rx(p, pair[1], at=start + timedelta(days=3), days=1)["alerts"] == []


def test_DM3_matrix_size():
    assert len(POSITIVE) == 14 and len({c for c, _, _ in POSITIVE}) == 7
    assert len(CONTROL) == 13
