# Health Care — Medication Safety prototype

Educational prototype of a hospital medication-safety workflow (registration → doctor → pharmacist → nurse) with a
fixed rule engine, an HMAC-chained audit log, and a bilingual UI (Arabic default, English). **Synthetic data only.
Not a clinically approved system.** AI is used for one explanatory feature only — **"Explain this alert"** — with
Groq (default) or Anthropic Claude; see [docs/AI_ARCHITECTURE.md](docs/AI_ARCHITECTURE.md).

## Quick start (local, about 5 minutes)
Requires Python 3.12.
```bash
git clone https://github.com/healthcare-shiraa/healthcare-demo.git
cd healthcare-demo
git checkout feature/i18n-ai-providers
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python tools/local_demo.py      # SQLite demo DB + all 7 illustrative alerts + .streamlit/secrets.toml (git-ignored)
streamlit run app.py            # open http://localhost:8501  (English: http://localhost:8501/?lang=en)
```
Sign in as `ph.lu` (pharmacist), `dr.lu` (doctor), `rn.lu` (nurse) or `reg.lu` (registration); the password is in
`local_demo/PASSWORD.txt`. The pharmacist's **Review list** shows the alerts and the **Explain this alert** button.

**Enable AI locally (optional):** edit `.streamlit/secrets.toml` — set `HC_DEV_AI_PROVIDER = "groq"` and fill
`HC_DEV_GROQ_API_KEY` and `HC_DEV_GROQ_MODEL` (a model id from your Groq account), or use `"anthropic"` with
`HC_DEV_ANTHROPIC_API_KEY` / `HC_DEV_ANTHROPIC_MODEL`. Restart Streamlit. Without a key the feature stays off and the
app works normally; if the provider fails, the original rule text is shown instead (labelled as not AI).
Never commit keys: `.streamlit/secrets.toml` is git-ignored.

**Tests:** `pip install -r requirements-dev.txt && python -m pytest` (SQLite). For PostgreSQL as well, set
`HC_PG_TEST_SUPERUSER_URL` (see the Arabic section "الاختبارات" below). Live provider checks (need a real key):
`tools/groq_live_ping.py`, `tools/ai_explain_streamlit_live_check.py`.

**Deployment:** Streamlit Community Cloud deploys from the branch configured in the app's settings (see
`DEPLOY.md`). The AI secrets go in Streamlit → App settings → Secrets (`.streamlit/secrets.toml.example` lists the
names). GitHub hosts the code only; it does not run the app.

---

# Health Care — نموذج أولي

نموذج أولي تعليمي لسير عمل سلامة الأدوية في مستشفى افتراضي. **بيانات اصطناعية فقط. ليس نظامًا سريريًا معتمدًا.**
الفحص والتنبيهات والمنع بقواعد ثابتة فقط. الذكاء الاصطناعي (Groq أو Anthropic Claude، يُختار من إعدادات الخادم) يُستخدم في ميزة واحدة تفسيرية: «اشرح لي هذا التنبيه»، ولا يتخذ أي قرار.
الواجهة ثنائية اللغة: العربية افتراضيًا والإنجليزية لغة ثانية (انظر «اللغة» أدناه).

> **القواعد والأدوية الحالية وهمية** (ملف `fixtures/test_ruleset.json`) ومسموحة في بيئة `test` فقط، لاختبار آليات النظام.
> القواعد السبع الحقيقية تُحمَّل بعد مراجعتها سريريًا عبر `scripts/load_ruleset.py`. تحميل ملف لا يعني اعتماده سريريًا.

## ما يعمل
- **موظف التسجيل:** تسجيل المرضى وتعديلهم، وحالة الحساسية (لا توجد / توجد / لم تُسجَّل)، وتاريخ الحساسيات مع سبب إلزامي للإزالة.
- **الطبيب:** إنشاء وصفة (دواء واحد) تُفحص تلقائيًا بالقواعد ثم تُرسل للصيدلي؛ إيقاف وصفاته؛ إغلاق الإحالات.
- **الصيدلي:** مراجعة كل وصفة؛ تسوية التنبيه الحرج بشروط قاعدته (لا يكفي تبرير حر)؛ الإقرار بغير الحرج؛ إعادة الفحص؛ اعتماد أو إعادة.
- **الممرض:** جدول الإعطاء؛ التحقق من رقم المريض والدواء وقرار الصيدلي؛ توثيق «أُعطيت» أو «لم تُعطَ» مع السبب والإحالة؛ منع توثيق «أُعطيت» عند تنبيه حرج غير محلول (النظام يمنع التوثيق ولا يمنع الإعطاء الفعلي).
- سجل تدقيق بسلسلة HMAC لكل العمليات، وصلاحيات يفرضها الخادم وقاعدة البيانات.
- **صفحات مشتركة للقراءة فقط** (أُضيفت في فرع `feature/zip-features`)، كلها محصورة في نطاق المستخدم (مساحة الزائر أو بيانات الفريق):
  - **لوحة المؤشرات:** أرقام ورسوم أعمدة للوصفات والتنبيهات وتوثيق الجرعات والإحالات المفتوحة ومحاولات التوثيق التي منعها النظام، مع تنزيل التقرير بصيغة CSV. موظف التسجيل يرى قسم المرضى فقط.
  - **سجل التنبيهات** (الطبيب والصيدلي والممرض): كل التنبيهات مع حالتها ومن سوّاها أو أقرّ بها ومتى، وتنزيلها CSV.
  - **سجل التدقيق:** أسطر السجل الخاصة بكيانات داخل النطاق، بفلاتر، وزر تحقق تشفيري من سلامة السلسلة كاملة دون تعديلها.
  - **«اشرح لي هذا التنبيه» (ذكاء اصطناعي، تفسيري فقط):** زر تحت التنبيه للطبيب والصيدلي والممرض يطلب من نموذج ذكاء اصطناعي (Groq أو Claude) شرحًا مبسّطًا بلغة الواجهة بحسب الدور: لماذا ظهر التنبيه، وماذا يمنع النظام، والخطوة التالية في سير العمل. التفاصيل في قسم «الذكاء الاصطناعي» أدناه.
  - **القواعد وحسابي:** بيانات الحساب، وصلاحيات الأدوار، والقواعد الفعّالة كما في قاعدة البيانات، والسياسات التشغيلية.

## تجربة الدورة كاملة محليًا (بيئة اختبار ببيانات وهمية)
```bash
pip install -r requirements-dev.txt
export HC_ENV=test HC_TEST_DATABASE_URL=sqlite:///hc_test.db HC_DISPLAY_TZ=Asia/Aden
export HC_TEST_AUDIT_HMAC_KEY="<مفتاح عشوائي 32 حرفًا أو أكثر>"
python scripts/init_db.py
python scripts/load_test_fixtures.py --with-medication-cycle
# حساب لكل دور (كلمة السر تُطلب بإدخال مخفي؛ لا توجد كلمة سر افتراضية)
python scripts/manage_users.py create --username reg.one --full-name "..." --role registration --operator "<اسمك>"
python scripts/manage_users.py create --username dr.one  --full-name "..." --role doctor       --operator "<اسمك>"
python scripts/manage_users.py create --username ph.one  --full-name "..." --role pharmacist   --operator "<اسمك>"
python scripts/manage_users.py create --username rn.one  --full-name "..." --role nurse        --operator "<اسمك>"
cp .streamlit/secrets.toml.example .streamlit/secrets.toml   # ثم عدّلي القيم لتطابق ما سبق (HC_ENV=test …)
streamlit run app.py
```
سيناريو مقترح: سجّلي مريضًا عنده «حساسية-اختبار-أ» ← الطبيب يصف «دواء-اختبار-أ» (يظهر تنبيه حرج وهمي T-R1)
← الصيدلي يستوفي شرطي التسوية ثم يعتمد ← الممرض يتحقق ويوثّق. وللمنع: وصفة «دواء-اختبار-ب» معتمدة ثم وصفة «دواء-اختبار-ج» للمريض نفسه (T-R2).

## الذكاء الاصطناعي: «اشرح لي هذا التنبيه» (`hc/ai_explain.py`)
- **ما يفعله:** يحوّل حقول القاعدة والتنبيه إلى شرح مبسّط بلغة الواجهة (عربي أو إنجليزي) يناسب دور المستخدم. يُعرض موسومًا باسم المزوّد والنموذج الفعليين: «شرح مولَّد بالذكاء الاصطناعي (المزوّد: …، النموذج: …)… تفسيري فقط وليس توصية طبية». محرك القواعد الثابت وحده يكشف ويصنّف ويمنع؛ الشرح لا يغيّر وصفة ولا تنبيهًا ولا اعتمادًا ولا قرارًا.
- **المزوّدون:** `HC_<ENV>_AI_PROVIDER` = `groq` (الافتراضي) أو `anthropic` أو `off`. لكل مزوّد مفتاح ونموذج مستقلان: `HC_<ENV>_GROQ_API_KEY`/`HC_<ENV>_GROQ_MODEL`، و`HC_<ENV>_ANTHROPIC_API_KEY`/`HC_<ENV>_ANTHROPIC_MODEL`. يُستخدم API الرسمي لكل مزوّد بمكتبته الرسمية (`groq`، `anthropic`) وعنوان ثابت في الكود (لا يُقرأ `ANTHROPIC_BASE_URL` ولا `GROQ_BASE_URL` من البيئة). لا يُفترض تطابق أسماء النماذج أو قدراتها بين المزوّدين: Groq يُسأل عن النموذج قبل أول طلب، وAnthropic يُرسل الطلب مباشرة وإن ردّ 404 يُعدّ النموذج غير متاح ويتوقف الطلب 10 دقائق. 429 يُعرض «حد المزوّد»، والمهلة وانقطاع الاتصال وباقي الأخطاء تُعرض نص القاعدة.
- **المدخلات:** حقول القاعدة والتنبيه وحالة سير العمل فقط، بلغة الواجهة. لا اسم مريض ولا رقم ملف ولا أسماء أدوية أو حساسيات ولا بيانات تعريفية.
- **ما لا يفعله:** لا يطلق تنبيهات، ولا يغيّر القواعد D-R1 إلى D-R7، ولا يسوّي ولا يعتمد ولا يمنع ولا يسمح. القرار للمحرك والصيدلي. كتابته الوحيدة سطرا سجل التدقيق (الحجز والنتيجة)، والاتصال بالنموذج خارج أي معاملة.
- **ما يُرسل للنموذج:** حقائق القاعدة الثابتة (الرمز والنص والسياسة والشروط)، ونوع المطابقة وصفًا عامًا (حساسية / تداخل)، والدور، وحقائق سير عمل ثابتة. لا اسم مريض، ولا رقم ملف، ولا عمر، ولا أرقام وصفات، ولا اسم الدواء في الوصفة ولا الحساسية المسجلة، ولا أسماء مستخدمين، ولا نص حر.
- **المدقق:** يرفض الجرعات والبدائل والتشخيص والتوصيات، والقواعد الأخرى، وأي اسم دواء أو حساسية من الدليل، ومعرّفات المرضى. عند الرفض أو فشل الخدمة أو حد المزوّد (429) أو عدم إتاحة النموذج يُعرض نص القاعدة الأصلي موسومًا بأنه ليس شرحًا من الذكاء الاصطناعي.
- **الحدود الأخرى:** 10 طلبات في الساعة لكل مساحة، و30 لكل المساحات معًا (أقل من الحد المجاني اليومي المعلن لـ Groq). الحجز ذري: العدّ وسطر الحجز `ai.explain` في معاملة واحدة تحت قفل سلسلة السجل، فلا تتجاوزه الجلسات المتزامنة ولا المساحات الجديدة. ثم سطر النتيجة `ai.explain_result`. وتخزين مؤقت للطلبات المتطابقة لا يُحسب من الحد. محاولة واحدة بمهلة 15 ثانية، و`service_tier="on_demand"` صراحة. قبل أول طلب (ثم كل ساعة) يُسأل الحساب عن النموذج المحدد، فإن لم يكن متاحًا يُعرض نص القاعدة. لا يُستخدم إلا من الأدوار السريرية وداخل النطاق.
- **التفعيل (Groq):** يضيف الفريق في أسرار Streamlit `HC_DEMO_GROQ_API_KEY` و`HC_DEMO_GROQ_MODEL` (إلزامي، بلا قيمة افتراضية) بعد تفعيل Zero Data Retention في حساب Groq.
- **التفعيل (Claude):** `HC_DEMO_AI_PROVIDER = "anthropic"` مع `HC_DEMO_ANTHROPIC_API_KEY` و`HC_DEMO_ANTHROPIC_MODEL` (معرّف نموذج متاح لحسابكم، بلا قيمة افتراضية).
- **التعطيل:** `HC_DEMO_AI_PROVIDER = "off"`، أو ترك المفتاح فارغًا. الاسمان القديمان `HC_DEMO_AI_API_KEY`/`HC_DEMO_AI_MODEL` لا يُقرآن. بلا مفتاح أو نموذج تبقى الميزة معطّلة ويعمل التطبيق كما هو. المفاتيح لا توضع في المستودع ولا تُعرض في الواجهة ولا في السجلات.
- **الاختبار:** `tests/test_ai_explain.py` و`tests/test_ai_explain_ui.py` و`tests/test_ai_explain_hardening.py` و`tests/test_ai_providers.py` (اختيار المزوّد، وClaude وGroq بمكتبتيهما الحقيقيتين وناقل HTTP وهمي، والشرح الإنجليزي) (التزامن، وأعطال المكتبة الحقيقية بناقل HTTP وهمي، وحماية المفتاح، وD-R6) بنموذج وهمي داخل الاختبارات فقط، يُوسَم مخرجه «ليس ذكاءً اصطناعيًا». والفحص الحي للقواعد السبع × الأدوار الثلاثة بالنموذج الحقيقي: `HC_AI_LIVE_KEY=… HC_AI_LIVE_MODEL=… python tools/ai_explain_live_check.py نتيجة.json`.

## اللغة (العربية / English)
- زر التبديل في صفحة الدخول، وفي الشريط العلوي، وفي الشريط الجانبي. يعرض اسم اللغة الأخرى («English» أو «العربية»).
- الاتجاه يتبع اللغة: RTL للعربية وLTR للإنجليزية، بالخطوط والألوان نفسها.
- الاختيار يبقى عند التنقل بين الصفحات وبعد الخروج، ويُحفظ في رابط الصفحة (`?lang=en`)، فيبقى بعد إعادة التحميل ويمكن مشاركة الرابط بالإنجليزية. جلسة جديدة بلا رابط تبدأ بالعربية.
- المكان الوحيد للترجمات: `hc/i18n_en.py` (النص العربي الأصلي هو المفتاح). الواجهة تستدعي `tr()` من `hc/i18n.py` فقط. نصوص القواعد التوضيحية مترجمة.
- **استثناءات موثقة:** أسماء المرضى والأدوية والحساسيات الاصطناعية بيانات وتبقى كما هي. سجل التدقيق يُحفظ بالعربية دائمًا كما كان، وتُعرض تفاصيل أسطره كما سُجّلت. النص الحر الذي يكتبه المستخدم يُعرض كما كُتب.
- الاختبارات: `tests/test_i18n.py` (النظام والكتالوج) و`tests/test_i18n_ui.py` (التبديل، الاتجاه، البقاء، ومسح كامل للواجهة الإنجليزية لكل الأدوار والصفحات).

## الإعدادات التشغيلية (بلا قيم افتراضية)
`scripts/set_policy.py`: `dose_window_minutes`، `late_documentation_max_hours` (رقم أو none)،
`missed_dose_sequence_policy` (strict|warn)، `max_treatment_days`. ما ينقص منها يوقف الوظيفة التي تحتاجه فقط.

## الملفات الرئيسية
| المسار | الغرض |
|---|---|
| `app.py` | الإطار: الدخول، القائمة الجانبية، توجيه الصفحات |
| `hc/ui/` | التصميم (`theme.py`) والمكونات المشتركة وشاشات الأدوار الأربعة |
| `hc/rules.py` | تحميل مجموعة القواعد ومحرك الفحص الثابت |
| `hc/prescriptions.py` · `hc/review.py` · `hc/administration.py` · `hc/doses.py` | دورة الدواء |
| `hc/reference.py` | الأدوية والتكرارات والأسباب والإعدادات |
| `hc/ai_explain.py` | «اشرح لي هذا التنبيه»: بناء المدخلات المنقّحة، والاتصال بـ Groq أو Anthropic، والمدقق، والرجوع إلى نص القاعدة |
| `hc/i18n.py` · `hc/i18n_en.py` | نظام الترجمة المركزي والكتالوج الإنجليزي |
| `hc/insights.py` · `hc/ui/insights.py` | لوحة المؤشرات، وسجل التنبيهات، وعرض سجل التدقيق، والقواعد الفعّالة (للقراءة فقط) |
| `hc/patients.py` · `hc/auth.py` · `hc/audit.py` · `hc/config.py` · `hc/db.py` | المرحلة الأولى |
| `schema/*.sql` | الجداول والمشغّلات لكل محرك (قسم دورة الدواء مولّد من `tools/gen_phase2_schema.py`) |
| `scripts/` | التهيئة، الحسابات، القواعد، الإعدادات، التحقق من السجل، تقرير الاختبارات |
| `fixtures/` | قواعد وإعدادات **وهمية** لبيئة الاختبار |
| `static/fonts/` | خط IBM Plex Sans Arabic (رخصة OFL) |
| `docs/screens/` | لقطات من تشغيل فعلي في المتصفح |

## الاختبارات
```bash
python -m pytest            # SQLite
HC_PG_TEST_SUPERUSER_URL="postgresql+psycopg://postgres@/postgres?host=/tmp&port=5433" python -m pytest
python scripts/make_test_report.py test-results.xml TEST_REPORT.md   # بعد --junitxml=test-results.xml
```
