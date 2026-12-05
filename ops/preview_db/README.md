# تحديث مخطط قاعدة healthcare-preview عبر GitHub Actions

الـ workflow: `.github/workflows/preview-db-upgrade.yml`، ويعمل عند الدفع إلى الفرع `ops/preview-db-upgrade` فقط.
لا يقرأ أسرار بيئة `demo` ولا أسرار الإنتاج.

## الإعداد (مرة واحدة، من واجهة GitHub ← Settings ← Environments)
1. بيئة **`healthcare-preview`**:
   - Deployment branches: Selected branches ← `ops/preview-db-upgrade`
   - Environment secrets:
     | الاسم | القيمة |
     |---|---|
     | `PREVIEW_ADMIN_DATABASE_URL` | عنوان `neondb_owner` لفرع healthcare-preview، اتصال مباشر (بلا `-pooler`) |
     | `PREVIEW_APP_DATABASE_URL` | عنوان حساب التطبيق (`hc_app`) كما في أسرار Streamlit لتطبيق المعاينة |
     | `PREVIEW_AUDIT_HMAC_KEY` | مفتاح سجل التدقيق كما في أسرار Streamlit لتطبيق المعاينة |
     | `NEON_API_KEY` | مفتاح Neon API (يفضّل مفتاحًا مقصورًا على مشروع المعاينة) |
   - (اختياري) Environment variable `NEON_PROJECT_ID` إن لم يستطع المفتاح سرد المشاريع.
2. بيئة **`healthcare-preview-approval`**: Required reviewers ← حسابك. بلا أسرار. لا تفعّلي «Prevent self-review».

## المراحل
| # | الوظيفة | تكتب في القاعدة؟ |
|---|---|---|
| 1 | الاختبارات + `rehearsal.py` (تجربة كاملة على PostgreSQL مؤقت، ومنها الحالات التي يجب أن تتوقف) | لا (قاعدة مؤقتة) |
| 2 | `gh_env.py` (الموافقة مفعّلة) + `preflight.py --mode initial` | لا |
| 3 | `backup.py create`: فرع Neon جديد من healthcare-preview | لا (فرع جديد في Neon فقط) |
| 4 | انتظار موافقتك (Review deployments ← Approve) | لا |
| 5 | `preflight.py --mode recheck` ← `backup.py verify` ← `scripts/init_db.py` ← `postcheck.py` | **نعم: init_db.py فقط** |

## شروط التوقف في المرحلة 2 (أي منها يوقف كل ما بعده)
- فرع Neon الذي يخدم المضيف ليس `healthcare-preview`، أو هو الفرع الافتراضي.
- حساب الإدارة ليس `neondb_owner`، أو حساب التطبيق هو المالك أو عضو فيه أو superuser.
- عنوان الإدارة عبر `-pooler`، أو العنوانان على مضيفين/قاعدتين مختلفتين.
- `meta.env` ليست `demo`، أو جدول/دالة لا يملكها `neondb_owner`، أو PostgreSQL أقدم من 14.
- الناقص من المخطط غير الجداول الثلاثة و`patients.space_id`.
- عدد المرضى ليس 4، أو سجل التدقيق ليس 92 سطرًا، أو `verify_chain` ليس `ok` بهذا المفتاح.
- في المرحلة 5: أي تغيير في البيانات أو السجل أو الصلاحيات منذ المرحلة 2.

## الاستعادة
فرع النسخة الاحتياطية يُذكر في ملخص المرحلة 3. من Neon Console: Branches ← healthcare-preview ← Restore ← من ذلك الفرع.
