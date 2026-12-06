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

---

# قاعدة المعاينة الجديدة healthcare-preview-v2 (سلسلة تدقيق جديدة بالمفتاح K)

الـ workflow: `.github/workflows/preview-v2.yml`، ويعمل عند الدفع إلى الفرع `ops/preview-v2` فقط.
دون وسم في رسالة الـ commit: الاختبارات و`v2_rehearsal.py` فقط (بلا أسرار ولا Neon).

| المرحلة | من ينفذها | الوسم | ماذا يحدث | يكتب؟ |
|---|---|---|---|---|
| 0 | الكود | — | الاختبارات + `v2_rehearsal.py` (Neon وهمي + PostgreSQL مؤقت) | لا |
| 1 | الـ workflow بعد موافقتك | `[v2-phase-1]` | `v2_neon.py plan` ← موافقة ← `v2_neon.py create`: نسخة احتياطية من healthcare-preview، والفرع `healthcare-preview-v2` ابنًا له بحوسبة، والقاعدة `healthcare` فيه | Neon فقط: 3 إضافات |
| 2 | أنتِ يدويًا | — | Neon Console: الفرع v2 ← Roles ← `hc_app` ← Reset password. ثم أسرار GitHub في بيئة healthcare-preview: `PREVIEW_V2_ADMIN_DATABASE_URL` و`PREVIEW_V2_APP_DATABASE_URL` (قاعدة `healthcare`، اتصال مباشر بلا `-pooler`) و`PREVIEW_V2_AUDIT_HMAC_KEY` (المفتاح K: القيمة وحدها، دون علامات تنصيص ولا مسافات) | أسرار فقط |
| 3 | الـ workflow بعد موافقتك | `[v2-phase-3]` | `v2_migrate.py --check-only` ← موافقة ← `v2_migrate.py` (الشروط مرة أخرى ← الكتابة في القاعدة الجديدة فقط ← التحقق) | القاعدة الجديدة فقط |
| 4 | أنتِ يدويًا | — | أسرار Streamlit لتطبيق المعاينة: عنوان `hc_app` الجديد، و`HC_DEMO_AUDIT_HMAC_KEY = "K"` (بين علامتي تنصيص TOML). مع إبقاء مفاتيح الذكاء الاصطناعي الحالية (Groq/Anthropic) كما هي. ثم Reboot ودخول واحد من التطبيق وتجربة ميزة الذكاء الاصطناعي | — |
| 4 | الـ workflow | `[v2-postcheck]` | `v2_postcheck.py`: السلسلة كلها مثبتة بالمفتاح K، وسطر الدخول كتبه التطبيق بالمفتاح نفسه | لا |

وسم واحد فقط في كل commit؛ أكثر من وسم = لا تعمل أي مرحلة. قبل `[v2-phase-3]` يُضبط `EXPECTED_USERS` في الـ workflow
بالعدد الذي يعرضه فحص الشروط، وقبل `[v2-postcheck]` يُضبط `MIGRATION_LAST_SEQ` من مخرج النقل.

ما يُنقل: القواعد والإعدادات التوضيحية (تُعاد من ملفات `demo/` وتُقارن بالمصدر جدولًا جدولًا، بما فيها المعرّفات)،
وحسابات الفريق مع `password_hash` كما هو (دون try.*). ما لا يُنقل: سجل التدقيق القديم، المريض، أي نشاط، الحسابات
والمساحات التجريبية. السطر الأول `audit.chain_genesis` يربط بآخر سطر في السلسلة القديمة ويصرّح بأن 1–10 غير مثبتة.

**التراجع:** قبل ربط Streamlit: حذف الفرع `healthcare-preview-v2` من Neon Console (لا شيء آخر تغيّر).
بعد الربط: إعادة أسرار Streamlit السابقة. الفرع `healthcare-preview` لا يُكتب فيه شيء في أي مرحلة.
