"""سيناريوهات اصطناعية تُزرع في مساحة كل زائر جديد.

تُبنى من القواعد المحمّلة فعلًا في القاعدة (لا أسماء أدوية أو قواعد مكتوبة في الكود)،
وتُنفَّذ بدوال الخادم نفسها وبالحسابات التجريبية داخل مساحة الزائر، فيُسجَّل كل شيء في السجل.
دخول الزرع يُسجَّل بإجراء مستقل (auth.trial_seed_login) حتى لا يُخلط بدخول الزائر ولا يُحسب في حد الدخول.

السيناريوهات:
1) مريض بلا حساسية معروفة: وصفة اعتمدها الصيدلي، وجرعتها الأولى مستحقة الآن ← يوثّقها الممرض.
2) مريض لديه حساسية تطابق قاعدة حساسية حرجة قابلة للتسوية: وصفة بالدواء المسبب تنتظر الصيدلي بتنبيه حرج.
3) مريض حالة حساسيته «لم تُسجَّل»: لا يستطيع الطبيب الوصف له حتى يوثّقها موظف التسجيل.
4) منع الإعطاء عند الممرض: وصفة معتمدة لمريض بلا حساسية، ثم وصفة أحدث للمريض نفسه بدواء تربطه به
   قاعدة تداخل حرجة سياستها «منع حتى الحل» (block_until_resolved). التنبيه الحرج غير المحلول على
   الوصفة الأحدث يمنع توثيق «أُعطيت» لجرعات الوصفة المعتمدة. المنع في الخادم (administration.safety_check)؛
   هذا السيناريو لا يغيّر منطقه، بل يجهّز البيانات التي تُظهره.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Mapping

from sqlalchemy import text

from . import patients as P
from . import prescriptions as RX
from . import review as RV
from . import rules as R
from .auth import Session, abort_trial, start_trial, trial_login
from .db import db_now
from .errors import DomainError, OperationFailed, SetupFailed
from .reference import get_policies
from .timefmt import parse_utc
from .trial import SYNTHETIC_NAMES
from hc.i18n import Msg


@dataclass
class SeedResult:
    patients: list[str] = field(default_factory=list)     # أرقام المرضى المزروعين
    problems: list[str] = field(default_factory=list)     # ما تعذّر زرعه (رسالة للزائر)
    block_steps: list[str] = field(default_factory=list)  # خطوات تجربة السيناريو 4 (مبنية من بياناته الفعلية)


GUIDE = (
    ("موظف التسجيل", "افتح ملف المريضة «هدى سعيد» ووثّق حالة الحساسية، ثم جرّب أن يصف لها الطبيب."),
    ("الطبيب", "أنشئ وصفة جديدة، أو راقب كيف يرفض النظام الوصف لمريض حالة حساسيته «لم تُسجَّل»."),
    ("الصيدلي", "راجع وصفة «ليلى عبدالله»: تنبيه حساسية حرج يمنع الاعتماد حتى تستوفي شروط القاعدة."),
    ("الممرض", "وثّق الجرعة المستحقة لـ«سالم ناصر» بعد التحقق من رقم المريض والجرعة، ثم جرّب سيناريو المنع أدناه."),
)


def _pick(conn) -> dict | None:
    rs = R.active_ruleset_id(conn)
    if rs is None:
        return None
    allergy = conn.execute(text(
        "SELECT rc.allergen_id, rc.medication_a_id AS med_id, rv.code FROM rule_conditions rc"
        " JOIN rule_versions rv ON rv.id = rc.rule_version_id"
        " WHERE rv.ruleset_version_id = :rs AND rv.rule_type = 'allergy' AND rv.severity = 'critical'"
        " AND rv.resolution_policy = 'conditional' ORDER BY rv.code LIMIT 1"), {"rs": rs}).mappings().first()
    if allergy is None:
        return None
    safe = conn.execute(text(
        "SELECT m.id FROM medications m WHERE m.id <> :m AND EXISTS"
        " (SELECT 1 FROM medication_frequencies mf WHERE mf.medication_id = m.id) ORDER BY m.id LIMIT 1"),
        {"m": allergy["med_id"]}).scalar_one_or_none()
    if safe is None:
        return None
    # قاعدة تداخل حرجة تمنع إعطاء الوصفة القائمة حتى الحل (للسيناريو 4). قد لا توجد؛ عندها لا يُزرع السيناريو 4.
    inter = conn.execute(text(
        "SELECT rc.medication_a_id AS a, rc.medication_b_id AS b, rv.code, rv.resolution_policy"
        " FROM rule_conditions rc JOIN rule_versions rv ON rv.id = rc.rule_version_id"
        " WHERE rv.ruleset_version_id = :rs AND rv.rule_type = 'interaction' AND rv.severity = 'critical'"
        " AND rv.existing_rx_policy = 'block_until_resolved'"
        " AND EXISTS (SELECT 1 FROM medication_frequencies mf WHERE mf.medication_id = rc.medication_a_id)"
        " AND EXISTS (SELECT 1 FROM medication_frequencies mf WHERE mf.medication_id = rc.medication_b_id)"
        " ORDER BY rv.code LIMIT 1"), {"rs": rs}).mappings().first()

    def med(mid):
        m = conn.execute(text("SELECT id, dose_min FROM medications WHERE id = :m"), {"m": mid}).mappings().one()
        f = conn.execute(text("SELECT f.id FROM frequencies f JOIN medication_frequencies mf ON mf.frequency_id = f.id"
                              " WHERE mf.medication_id = :m ORDER BY f.interval_hours DESC, f.id LIMIT 1"),
                         {"m": mid}).scalar_one()
        name, unit = conn.execute(text("SELECT name, unit FROM medications WHERE id = :m"), {"m": mid}).one()
        return {"id": m["id"], "dose": m["dose_min"], "freq": f, "name": name, "unit": unit}

    return {"allergen_id": allergy["allergen_id"], "allergy_med": med(allergy["med_id"]), "safe_med": med(safe),
            "rule": allergy["code"],
            "interaction": None if inter is None else {"existing": med(inter["a"]), "newer": med(inter["b"]),
                                                       "code": inter["code"], "policy": inter["resolution_policy"]}}


def _start(ctx):
    with ctx.engine.connect() as conn:
        now = parse_utc(db_now(conn))
    # بعد دقيقة من الآن: لا تُرفض بداية «في الماضي»، وتكون الجرعة الأولى ضمن النافذة (مستحقة)
    return now.replace(second=0, microsecond=0) + timedelta(minutes=1)


def seed_space(ctx, session: Session, trial_passwords: Mapping[str, str]) -> SeedResult:
    out = SeedResult()
    space = (session.space_id, session.space_token)

    def step(label, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except (DomainError, OperationFailed) as e:
            out.problems.append(f"{label}: {getattr(e, 'message', str(e))}")
            return None

    def as_role(role):
        if role == session.role:
            return session
        return step(Msg('دخول {role}', role=role), trial_login, ctx, role, trial_passwords, space=space,
                    action="auth.trial_seed_login", via="scenario_seed")

    reg = as_role("registration")
    if reg is None:
        return out
    with ctx.engine.connect() as conn:
        pick = _pick(conn)
    a = step("مريض 1", P.create_patient, ctx, reg, full_name=SYNTHETIC_NAMES[1], age=63, allergy_status="none_known")
    b = step("مريض 2", P.create_patient, ctx, reg, full_name=SYNTHETIC_NAMES[0], age=46,
             allergy_status="has_allergies" if pick else "none_known",
             allergen_ids=[pick["allergen_id"]] if pick else None)
    c = step("مريض 3", P.create_patient, ctx, reg, full_name=SYNTHETIC_NAMES[2], age=29, allergy_status="not_recorded")
    d = step("مريض 4", P.create_patient, ctx, reg, full_name=SYNTHETIC_NAMES[3], age=55, allergy_status="none_known")
    out.patients = [p["mrn"] for p in (a, b, c, d) if p]
    if pick is None:
        out.problems.append("لا توجد قواعد محمّلة مناسبة؛ زُرع المرضى فقط دون وصفات.")
        return out

    doc, ph = as_role("doctor"), as_role("pharmacist")
    if doc is None or ph is None:
        return out
    if a:
        m = pick["safe_med"]
        rx = step("وصفة المريض 1", RX.create_prescription, ctx, doc, patient_id=a["id"], medication_id=m["id"],
                  dose=m["dose"], frequency_id=m["freq"], start_at=_start(ctx), duration_days=1)
        det = step("تفاصيل وصفة المريض 1", RX.get_detail, ctx, ph, rx["prescription_id"]) if rx else None
        if det:
            for al in det["alerts"]:
                if al["state"] == "needs_ack":
                    step("إقرار تنبيه", RV.acknowledge_alert, ctx, ph, al["id"])
            step("اعتماد وصفة المريض 1", RV.approve, ctx, ph, rx["prescription_id"],
                 note="إعداد سيناريو تجريبي: اعتماد آلي عند إنشاء المساحة، وليس اعتمادًا سريريًا")
    if b:
        m = pick["allergy_med"]
        step("وصفة المريض 2", RX.create_prescription, ctx, doc, patient_id=b["id"], medication_id=m["id"],
             dose=m["dose"], frequency_id=m["freq"], start_at=_start(ctx), duration_days=1)
    if d:
        _seed_block_scenario(ctx, out, step, doc, ph, d, pick.get("interaction"))
    return out


SETUP_FAILED_MESSAGE = ("تعذّر تجهيز مساحة تجربة كاملة، فأُلغيت المساحة ولم تُفتح، ولم يُعرض منها شيء. "
                        "أعد المحاولة بعد قليل، وإذا تكرر ذلك فتواصل مع فريق المشروع.")


def start_seeded_trial(ctx, role: str, trial_passwords: Mapping[str, str]) -> tuple[Session, SeedResult]:
    """يبدأ تجربة ويزرع سيناريوهاتها كوحدة واحدة من جهة الزائر: إما مساحة كاملة، أو لا مساحة.

    الزرع خطوات مستقلة (لكل منها معاملتها وسطر سجلها)، فلا يمكن جعله معاملة واحدة دون تغيير منطق العمليات.
    البديل: عند أي خطوة لم تكتمل، أو خطأ غير متوقع، تُلغى المساحة فورًا (trial.space_abort) ويُرفع SetupFailed،
    فلا تُسلَّم الجلسة ولا الرمز للزائر. ولو فشل الإلغاء نفسه يبقى الرمز غير معروف لأحد، وتنتهي المساحة بعد مدتها.
    """
    session = start_trial(ctx, role, trial_passwords)
    try:
        seed = seed_space(ctx, session, trial_passwords)
        reason = "incomplete" if seed.problems else None
        failed = [p.split(":", 1)[0] for p in seed.problems]
    except Exception as e:  # خطأ غير متوقع أثناء الزرع: لا نترك مساحة ناقصة
        logging.getLogger(__name__).exception("trial seeding crashed for space %s", session.space_id)
        seed, reason, failed = None, "unexpected_error", [type(e).__name__]
    if reason is None:
        return session, seed
    try:
        abort_trial(ctx, session, reason=reason, failed_steps=failed)
    except (DomainError, OperationFailed):
        logging.getLogger(__name__).exception("trial abort failed for space %s", session.space_id)
    raise SetupFailed(SETUP_FAILED_MESSAGE, details={"reason": reason})


def _seed_block_scenario(ctx, out: SeedResult, step, doc, ph, patient: dict, inter: dict | None) -> None:
    """السيناريو 4: وصفة معتمدة، ثم وصفة أحدث يظهر عليها تنبيه تداخل حرج غير محلول يشير إلى الأولى."""
    if inter is None:
        out.problems.append("لا توجد في القواعد المحمّلة قاعدة تداخل حرجة تمنع الإعطاء؛ لم يُزرع سيناريو المنع.")
        return
    old, new = inter["existing"], inter["newer"]
    rx1 = step("وصفة المريض 4 (القائمة)", RX.create_prescription, ctx, doc, patient_id=patient["id"],
               medication_id=old["id"], dose=old["dose"], frequency_id=old["freq"], start_at=_start(ctx),
               duration_days=1)
    if not rx1:
        return
    # الترتيب مهم: الاعتماد أولًا، ثم الوصفة الأحدث (وإلا رفض الاعتماد لظهور تنبيه جديد عند إعادة الفحص)
    det = step("تفاصيل وصفة المريض 4", RX.get_detail, ctx, ph, rx1["prescription_id"])
    if det is None:
        return
    for al in det["alerts"]:
        if al["state"] == "needs_ack":
            step("إقرار تنبيه", RV.acknowledge_alert, ctx, ph, al["id"])
    if step("اعتماد وصفة المريض 4", RV.approve, ctx, ph, rx1["prescription_id"],
            note="إعداد سيناريو تجريبي: اعتماد آلي عند إنشاء المساحة، وليس اعتمادًا سريريًا") is None:
        return
    rx2 = step("وصفة المريض 4 (الأحدث)", RX.create_prescription, ctx, doc, patient_id=patient["id"],
               medication_id=new["id"], dose=new["dose"], frequency_id=new["freq"], start_at=_start(ctx),
               duration_days=1)
    if not rx2:
        return
    if not any(a["code"] == inter["code"] and a["severity"] == "critical" for a in rx2["alerts"]):
        out.problems.append(Msg('لم يظهر التنبيه الحرج {code} المتوقع على الوصفة الأحدث؛ سيناريو المنع غير مكتمل.', code=inter['code']))
        return
    name = patient["full_name"].replace(" (اصطناعي)", "")
    with ctx.engine.connect() as conn:  # النافذة من الإعداد المعتمد في القاعدة (60 دقيقة في نسخة العرض)
        window = get_policies(conn).get("dose_window_minutes")
    fix = ("أعد الوصفة الأحدث للطبيب (قاعدتها لا تقبل التسوية)" if inter["policy"] == "return_only"
           else "سوِّ التنبيه باستيفاء شروط القاعدة، أو أعد الوصفة للطبيب")
    timing = (Msg('الجرعة مستحقة الآن، وتبقى «مستحقة» نحو {window} دقيقة من بدء التجربة (نافذة الإعطاء في إعدادات العرض). جرّبها قبل انتهاء هذه المدة؛ بعدها تصبح «فائتة» ويبقى المنع قائمًا، لكن التوثيق سيطلب سبب التأخير.', window=window)
              if window else "")
    out.block_steps = [
        "للتوضيح: اعتماد الوصفة الأولى تم آليًا عند إنشاء مساحتك، كجزء من إعداد هذا السيناريو التجريبي، "
        "وليس مراجعة أو اعتمادًا سريريًا حقيقيًا. القواعد توضيحية وغير معتمدة سريريًا.",
        *([timing] if timing else []),
        Msg('بدور **الممرض**: افتح «جدول الإعطاء» واختر جرعة «{name}» ({mrn}) من «{name2}». ستظهر رسالة «يُمنع توثيق الإعطاء الآن»: على وصفة أحدث للمريض نفسه («{name3}») تنبيه حرج غير محلول ({code}) يشير إلى هذه الوصفة.', name=name, mrn=patient['mrn'], name2=old['name'], name3=new['name'], code=inter['code']),
        Msg('جرّب التوثيق رغم ذلك: اختر «أُعطيت»، واكتب رقم المريض {mrn}، وأكّد التحققين، واكتب الجرعة {dose}، ثم اضغط «توثيق». يرفض الخادم العملية ويعرض السبب، ولا يُحفظ أي توثيق، ويُسجَّل الرفض في السجل.', mrn=patient['mrn'], dose=old['dose']),
        "«لم تُعطَ» مع السبب مقبولة دائمًا، ويمكن إحالة الحالة للطبيب.",
        Msg('لرفع المنع: بدّل إلى **الصيدلي** وراجع الوصفة الأحدث في «قائمة المراجعة»: {fix}. ثم عد إلى **الممرض**: يختفي المنع عن هذه الجرعة.', fix=fix),
    ]
