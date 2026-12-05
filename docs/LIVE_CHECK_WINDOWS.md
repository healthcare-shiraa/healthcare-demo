# الفحص الحي لـ Groq على Windows: خطوات التشخيص

كل الأوامر هنا للقراءة فقط. لا تعطّل Windows Defender ولا Smart App Control ولا أي حماية.
المفتاح يُدخل مخفيًا، ولا يُلصق في المحادثة ولا يُحفظ في ملف.

## 1. هل يعمل Python أصلًا؟ (PowerShell)
```powershell
where.exe python
python --version
python -c "import ssl, sys; print(sys.executable); print(ssl.OPENSSL_VERSION)"
```
- إن ظهرت رسالة من Windows بدل رقم الإصدار (مثل «حظرت سياسة التحكم بالتطبيقات هذا الملف» أو
  «This app has been blocked»)، فالمنع من نظام التشغيل قبل Python. انسخ نص الرسالة كما هو، أو التقط صورة لها.
- إن ظهر `python is not recognized` أو فُتح متجر Microsoft، فـ Python غير مثبت أو غير موجود في PATH.

## 2. سجلات المنع (للقراءة فقط؛ قد تحتاج PowerShell كمسؤول)
```powershell
# Smart App Control: Off / Evaluation / On
Get-MpComputerStatus | Select-Object SmartAppControlState
# أحداث Code Integrity (3077 = منع فعلي، 3076 = تدقيق، 3033 = مستوى توقيع غير كافٍ)
Get-WinEvent -LogName 'Microsoft-Windows-CodeIntegrity/Operational' -MaxEvents 30 |
  Where-Object { $_.Id -in 3033,3034,3076,3077 } | Format-List TimeCreated, Id, Message
# AppLocker إن كان مفعّلًا في المؤسسة
Get-WinEvent -LogName 'Microsoft-Windows-AppLocker/EXE and DLL' -MaxEvents 20 -ErrorAction SilentlyContinue |
  Format-List TimeCreated, Id, Message
```
تحتوي الأحداث على مسار الملف الممنوع (مثل `python.exe` أو ملف `.pyd`/`.dll` داخل `site-packages`).
هذا هو الدليل الذي يحدد السبب. لا يُستنتج السبب دون هذه الرسالة أو هذا الحدث.

## 3. الاتصال بـ Groq (بعد نجاح الخطوة 1)
```powershell
cd <مجلد المشروع>
python -m pip install -r requirements.txt
$env:HC_DEMO_GROQ_API_KEY = Read-Host -MaskInput "Groq key"
$env:HC_DEMO_GROQ_MODEL = "qwen/qwen3.8-27b"
python tools\groq_live_ping.py --json groq_ping_result.json
```
الأداة تطبع كل مرحلة مع نوع الخطأ الأصلي: Python، والمكتبات، وDNS، وTLS، و`/models`، والنموذج، والطلب،
وعميل التطبيق. ملف `groq_ping_result.json` منقّح من المفتاح ويمكن مشاركته.

## 4. الشرح داخل واجهة Streamlit (بعد نجاح الخطوة 3)
```powershell
python tools\ai_explain_streamlit_live_check.py --out streamlit_live_check.json
```
يرسل الفحص 7 طلبات حقيقية (D-R1..D-R7) بفاصل 25 ثانية، ثم يجري فحص فشل حقيقي باسم نموذج غير موجود.
يستغرق نحو 4 دقائق.

## 5. بعد الانتهاء
```powershell
Remove-Item Env:HC_DEMO_GROQ_API_KEY
```
