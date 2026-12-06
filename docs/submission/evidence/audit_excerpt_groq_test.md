# مقتطف سجل التدقيق — اختبار Groq الحي (6 ديسمبر 2026، قاعدة العرض المحلية)

سلسلة HMAC: سليمة (ok=True، 70 سجلًا، بلا مشكلات). الأوقات UTC. لا يُخزَّن أي مفتاح أو نص طلب.

| seq | الوقت | المستخدم | العملية | الكيان | التفاصيل |
|---|---|---|---|---|---|
| 53 | 11:43:14 | ph.lu | auth.login | user 3 |  |
| 54 | 11:43:24 | ph.lu | ai.explain | alert 4 | {"provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "ar"} |
| 55 | 11:43:25 | ph.lu | ai.explain_result | alert 4 | {"result": "ai", "provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "ar"} |
| 56 | 11:43:47 | ph.lu | alert.resolve | alert 4 |  |
| 57 | 11:43:53 | ph.lu | rx.review | prescription 7 | {"decision": "approved"} |
| 58 | 11:44:05 | ph.lu | auth.login | user 3 |  |
| 59 | 11:44:15 | ph.lu | ai.explain | alert 7 | {"provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "en"} |
| 60 | 11:44:16 | ph.lu | ai.explain_result | alert 7 | {"result": "ai", "provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "en"} |
| 61 | 11:44:35 | ph.lu | alert.acknowledge | alert 7 |  |
| 62 | 11:44:40 | ph.lu | rx.review | prescription 12 | {"decision": "approved"} |
| 63 | 11:44:54 | ph.lu | auth.login | user 3 |  |
| 64 | 11:45:04 | ph.lu | ai.explain | alert 2 | {"provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "ar"} |
| 65 | 11:45:06 | ph.lu | ai.explain_result | alert 2 | {"result": "ai", "provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "ar"} |
| 66 | 11:45:55 | ph.lu | auth.login | user 3 |  |
| 67 | 11:46:05 | ph.lu | ai.explain | alert 5 | {"provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "en"} |
| 68 | 11:46:05 | ph.lu | ai.explain_result | alert 5 | {"result": "rule_text", "reason": "service_error", "error_type": "APIConnectionError", "provider": "Groq", "model": "qwen/qwen3.8-27b", "lang": "en"} |
| 69 | 11:46:27 | ph.lu | alert.resolve | alert 5 |  |
| 70 | 11:46:33 | ph.lu | rx.review | prescription 9 | {"decision": "approved"} |
