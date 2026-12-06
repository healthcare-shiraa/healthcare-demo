# تشغيل محلي: محاولات مرفوضة وسلامة السلسلة (6 ديسمبر 2026)

القاعدة: نسخة عرض محلية `demo` على PostgreSQL محلي (`hc_video`) ببيانات اصطناعية — ليست قاعدة الإنتاج.
الاتصال بحساب التطبيق المحدود، كما في النشر.

| المحاولة | النتيجة |
|---|---|
| ممرض يسجّل مريضًا | مرفوضة: `PermissionDenied: role_not_allowed` |
| طبيب يعتمد وصفة | مرفوضة: `PermissionDenied: role_not_allowed` |
| صيدلي يوثّق جرعة | مرفوضة: `PermissionDenied: role_not_allowed` |
| جلسة مزوّرة (مستخدم غير موجود) | مرفوضة: `PermissionDenied: inactive_or_missing` |
| جلسة قديمة (إصدار بيانات دخول قديم) | مرفوضة: `PermissionDenied: stale_session` |

سجل التدقيق بعد المحاولات: `success` 62، `denied` 5.
`verify_chain`: ok=True، count=67، problems=0.

قبل المحاولات (بعد تشغيل فحص الواجهة، قراءة فقط): ok=True، count=58.
