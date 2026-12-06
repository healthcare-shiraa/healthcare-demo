# "Explain this alert" — AI architecture and safety limits

Code: `hc/ai_explain.py` (logic), `hc/ui/common.py` (button and display), `hc/config.py` (settings).
Tests: `tests/test_ai_explain.py`, `tests/test_ai_explain_ui.py`, `tests/test_ai_explain_hardening.py`,
`tests/test_ai_providers.py`, `tests/test_ai_config_resilience.py`.

## What it is
A button under each medication alert, shown to the doctor, pharmacist and nurse roles. It asks a language
model for a short, role-specific explanation in the current UI language (Arabic or English): why the alert
appeared, what the system blocks, and the next workflow step. **It is explanatory only.** The fixed rule
engine alone detects, classifies and blocks. The explanation changes no prescription, alert, approval or decision.

## Flow
1. **Settings** (server side, from Streamlit secrets): `HC_<ENV>_AI_PROVIDER` = `groq` (default) | `anthropic` | `off`.
   Each provider has its own key and model: `HC_<ENV>_GROQ_API_KEY` / `HC_<ENV>_GROQ_MODEL`,
   `HC_<ENV>_ANTHROPIC_API_KEY` / `HC_<ENV>_ANTHROPIC_MODEL`. There is no default model. A missing or malformed
   key/model disables the feature only (the app keeps running) and is logged by reason code, never by value.
2. **Input** (sanitised): the rule's fixed facts (code, text, policy, conditions), the match type in general
   terms (allergy / interaction), the role, and fixed workflow facts. **Never sent:** patient name, MRN, age,
   prescription numbers, the prescribed drug or recorded allergy names, user names, free text.
3. **Rate limit and reservation:** 10 requests per hour per space and 30 per hour overall. The count and the
   `ai.explain` reservation row are written in one transaction under the audit-chain lock, so concurrent sessions
   cannot exceed the limits. Identical requests are served from a cache and do not count.
4. **Call:** the provider's official SDK (`groq`, `anthropic`) with a fixed API URL (base-URL environment
   variables are ignored), one attempt, 15 s timeout, outside any database transaction. Groq: the model is checked
   against the account's model list before the first call and hourly. Anthropic: HTTP 404 marks the model
   unavailable for 10 minutes.
5. **Validator:** rejects doses, alternatives, diagnoses, recommendations, other rules, any drug or allergen name
   from the catalogue, and patient identifiers (Arabic and English patterns).
6. **Display:** an accepted answer is labelled with the real provider and model ("AI-generated explanation …
   explanatory only, not medical advice"). Otherwise the **original rule text** is shown, labelled as *not* an AI
   explanation. Fallback cases: provider off, connection error or timeout, authentication error, rate limit
   (HTTP 429, shown as "provider limit"), model unavailable, validator rejection.
7. **Audit:** `ai.explain` (reservation) and `ai.explain_result` (outcome, reason, error type, provider, model,
   language, payload SHA-256) rows in the HMAC audit chain. No key and no prompt text are stored.

## Safety limitations
- Synthetic data and illustrative rules only. **Not a clinically approved system.** Explanations must be
  clinically reviewed before any real use (`tools/ai_explain_live_check.py` produces a review sheet).
- The validator is pattern-based. It reduces, but cannot eliminate, the risk of an unsafe sentence; the label
  and the unchanged rule engine are the primary safeguards.
- The model's quality and availability depend on the provider account (free tiers have daily/minute limits).
- Enable Groq's Zero Data Retention before use. Keys live only in Streamlit secrets or a local, git-ignored
  `.streamlit/secrets.toml`; never in the repository, README, logs or chat.
