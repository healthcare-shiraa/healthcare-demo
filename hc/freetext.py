"""فحص الحقول النصية الحرة (الأسباب والملاحظات) لتقليل خطر إدخال بيانات شخصية حقيقية.

هذا نموذج ببيانات اصطناعية فقط. الفحص هنا **تقليل للخطر، لا ضمان**: يرفض الأنماط الواضحة
(أرقام طويلة تشبه الهوية أو الهاتف، وعناوين البريد الإلكتروني)، لكنه لا يستطيع اكتشاف كل البيانات الشخصية؛
مثلًا الأسماء الحقيقية لا يمكن تمييزها عن النص العادي آليًا. لذلك يرافقه تحذير صريح في الواجهة.

يُطبَّق في الخادم على كل حقول الأسباب والملاحظات (لكل الحسابات)، فلا يمكن تجاوزه من الواجهة.
النص المرفوض لا يُحفظ في سجل التدقيق؛ يُسجَّل اسم الحقل ونوع النمط فقط.
"""
from __future__ import annotations

import re

from .errors import ValidationFailed

MIN_DIGIT_RUN = 7  # أرقام الهوية والهواتف أطول من ذلك؛ الجرعات والأرقام القصيرة وأرقام المرضى (HC-0001) مسموحة

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_DATE = re.compile(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b|\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b")
_SEPARATED_DIGITS = re.compile(r"(?<=\d)[\s\-.()/]+(?=\d)")
_LONG_NUMBER = re.compile(r"\d{%d,}" % MIN_DIGIT_RUN)
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")

MESSAGE = ("يبدو أن النص يحتوي رقمًا طويلًا (مثل رقم هوية أو هاتف) أو بريدًا إلكترونيًا. "
           "هذا نموذج ببيانات اصطناعية فقط: اكتب وصفًا عامًا دون أي بيانات شخصية حقيقية.")


def suspicious_pattern(text: str | None) -> str | None:
    """يعيد نوع النمط المشتبه ('long_number' أو 'email') أو None."""
    if not text:
        return None
    t = text.translate(_DIGITS)
    if _EMAIL.search(t):
        return "email"
    t = _DATE.sub(" ", t)                 # التواريخ ليست بيانات شخصية: تُستبعد قبل فحص الأرقام
    t = _SEPARATED_DIGITS.sub("", t)      # 055 123 4567 أو 1-234-567-890 تُعامل رقمًا واحدًا
    if _LONG_NUMBER.search(t):
        return "long_number"
    return None


def screen(text: str | None, field: str) -> str | None:
    """يرفض النص إن احتوى نمطًا مشتبهًا. يعيد النص كما هو إن لم يحتوِ."""
    kind = suspicious_pattern(text)
    if kind:
        raise ValidationFailed(MESSAGE, code="personal_data_suspected", details={"field": field, "pattern": kind})
    return text
