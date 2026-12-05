"""التسميات العربية لحالات النظام (مكان واحد للنصوص)."""
from hc.i18n import TrDict

RX_STATUS = TrDict({
    "awaiting_pharmacist": "بانتظار الصيدلي",
    "approved": "معتمدة",
    "returned": "مُعادة للطبيب",
    "stopped": "موقوفة",
    "ended": "منتهية",
})
DOSE_STATUS = TrDict({
    "upcoming": "قادمة",
    "due": "مستحقة الآن",
    "missed": "فائتة غير موثقة",
    "given": "أُعطيت",
    "not_given": "لم تُعطَ",
    "cancelled": "ملغاة بالإيقاف",
    "unknown": "تعذّر الحساب (إعداد ناقص)",
})
TIMING = TrDict({"on_time": "في الموعد", "early": "مبكرة", "late": "متأخرة"})
SEVERITY = TrDict({"critical": "حرج", "non_critical": "غير حرج"})
RULE_TYPE = TrDict({"allergy": "حساسية", "interaction": "تداخل دوائي"})
RESOLUTION_POLICY = TrDict({"return_only": "إعادة إلزامية للطبيب", "conditional": "تسوية بشروط"})
EXISTING_RX_POLICY = TrDict({"block_until_resolved": "منع جرعات الوصفة القائمة حتى التسوية",
                      "warn_only": "تحذير دون منع"})
REVIEW_DECISION = TrDict({"approved": "اعتماد", "returned": "إعادة للطبيب"})
REFERRAL_ACTION = TrDict({"stopped": "أوقفتُ الوصفة", "new_prescription": "أنشأتُ وصفة جديدة",
                   "no_action": "لا إجراء"})
