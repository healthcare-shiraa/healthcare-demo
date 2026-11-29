"""عزل بيانات مساحات الزوار — يُفرض في الخادم.

القاعدة: كل مريض له space_id. حساب الفريق يرى ويعدّل المرضى الذين space_id لهم فارغ فقط،
والحساب التجريبي يرى ويعدّل مرضى مساحته فقط. كل البيانات السريرية الأخرى (الوصفات، التنبيهات،
الجرعات، التوثيق، الإحالات) مرتبطة بالمريض، فتُفحص بتتبعها إلى المريض.

require_user يضع في user["space_id"] النطاق الصحيح بعد التحقق من رمز المساحة. الدوال هنا
تستخدم تلك القيمة فقط، ولا تأخذ النطاق من الواجهة.

الوصول إلى معرّف خارج النطاق يُرد عليه برسالة «غير موجود» نفسها التي تظهر لمعرّف غير موجود فعلًا،
حتى لا يكشف الرد وجود سجل لزائر آخر. ويُسجَّل في السجل برمز out_of_scope.
"""
from __future__ import annotations

from sqlalchemy import text

from .errors import NotFound


class OutOfScope(NotFound):
    code = "out_of_scope"


def clause(user: dict, alias: str = "p") -> tuple[str, dict]:
    """شرط SQL على جدول المرضى (بالاسم المستعار alias) يحصر النتائج في نطاق المستخدم."""
    sp = user["space_id"]
    if sp is None:
        return f"{alias}.space_id IS NULL", {}
    return f"{alias}.space_id = :_scope_space", {"_scope_space": sp}


def _enforce(user: dict, row, message: str, entity_type: str, entity_id) -> int:
    if row is None:
        raise NotFound(message, entity_type=entity_type, entity_id=str(entity_id))
    patient_id, space_id = row[0], row[1]
    if space_id != user["space_id"]:
        raise OutOfScope(message, entity_type=entity_type, entity_id=str(entity_id),
                         details={"reason": "out_of_scope"})
    return patient_id


def patient(conn, user: dict, patient_id) -> int:
    row = conn.execute(text("SELECT id, space_id FROM patients WHERE id = :i"), {"i": patient_id}).first()
    return _enforce(user, row, "المريض غير موجود", "patient", patient_id)


def prescription(conn, user: dict, rx_id) -> int:
    row = conn.execute(text("SELECT p.id, p.space_id FROM prescriptions rx JOIN patients p ON p.id = rx.patient_id"
                            " WHERE rx.id = :i"), {"i": rx_id}).first()
    return _enforce(user, row, "الوصفة غير موجودة", "prescription", rx_id)


def alert(conn, user: dict, alert_id) -> int:
    row = conn.execute(text("SELECT p.id, p.space_id FROM alerts a JOIN prescriptions rx ON rx.id = a.prescription_id"
                            " JOIN patients p ON p.id = rx.patient_id WHERE a.id = :i"), {"i": alert_id}).first()
    return _enforce(user, row, "التنبيه غير موجود", "alert", alert_id)


def dose(conn, user: dict, dose_id) -> int:
    row = conn.execute(text("SELECT p.id, p.space_id FROM scheduled_doses d"
                            " JOIN prescriptions rx ON rx.id = d.prescription_id JOIN patients p ON p.id = rx.patient_id"
                            " WHERE d.id = :i"), {"i": dose_id}).first()
    return _enforce(user, row, "الجرعة غير موجودة", "dose", dose_id)


def referral(conn, user: dict, referral_id) -> int:
    row = conn.execute(text("SELECT p.id, p.space_id FROM referrals rf"
                            " JOIN administrations ad ON ad.id = rf.administration_id"
                            " JOIN scheduled_doses d ON d.id = ad.scheduled_dose_id"
                            " JOIN prescriptions rx ON rx.id = d.prescription_id JOIN patients p ON p.id = rx.patient_id"
                            " WHERE rf.id = :i"), {"i": referral_id}).first()
    return _enforce(user, row, "الإحالة غير موجودة", "referral", referral_id)
