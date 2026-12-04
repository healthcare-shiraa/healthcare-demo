"""ناقل HTTP وهمي لمكتبة groq الحقيقية (بلا شبكة): يحاكي GET /openai/v1/models/{id} وPOST /openai/v1/chat/completions."""
from __future__ import annotations

import json

import httpx

from hc import ai_explain as AX

TEST_KEY = "gsk_" + "t" * 40
MODEL = "test-org/test-model"


def chat_body(content: str, model: str = MODEL) -> dict:
    return {"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def model_body(model: str = MODEL, active: bool = True) -> dict:
    return {"id": model, "object": "model", "created": 1, "owned_by": "test", "active": active, "context_window": 8192}


def models_body(*items: dict) -> dict:
    """قائمة نماذج الحساب. الافتراضي: نموذج الاختبار ونموذج استدلالي، كلاهما نشط."""
    return {"object": "list", "data": list(items) or [model_body(MODEL), model_body("openai/gpt-oss-test")]}


def err(status: int, typ: str = "error"):
    return lambda req: httpx.Response(status, json={"error": {"message": "x", "type": typ}})


def router(*, chat=None, models=None, seen: list | None = None):
    """chat/models: دالة (req) -> Response. الافتراضي نجاح. seen تجمع كل طلب (method, url, headers, body)."""
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append({"method": req.method, "url": str(req.url), "headers": dict(req.headers),
                         "body": json.loads(req.content) if req.content else None})
        if req.url.path == "/openai/v1/models":
            return (models or (lambda r: httpx.Response(200, json=models_body())))(req)
        if req.url.path == "/openai/v1/chat/completions":
            return (chat or (lambda r: httpx.Response(200, json=chat_body("نص"))))(req)
        return httpx.Response(404, json={"error": {"message": "no route"}})
    return handler


def real_client(handler, key: str = TEST_KEY, model: str = MODEL) -> "AX.GroqClient":
    import groq
    c = AX.GroqClient(key, model)
    c._client = groq.Groq(api_key=key, base_url=AX.API_BASE_URL, max_retries=0, timeout=2.0,
                          http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return c
