"""ناقل HTTP وهمي لمكتبة anthropic الحقيقية (بلا شبكة): يحاكي POST /v1/messages.

مكتبة anthropic 2.x تعتمد httpx2 (لا httpx)، لذا يُبنى الناقل الوهمي منها."""
from __future__ import annotations

import json

import httpx2 as httpx

from hc import ai_explain as AX

TEST_KEY = "sk-ant-" + "t" * 40
MODEL = "claude-test-model"


def message_body(text: str, model: str = MODEL) -> dict:
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}}


def err(status: int, typ: str = "api_error"):
    return lambda req: httpx.Response(status, json={"type": "error", "error": {"type": typ, "message": "x"}})


def router(*, messages=None, seen: list | None = None):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append({"method": req.method, "url": str(req.url), "headers": dict(req.headers),
                         "body": json.loads(req.content) if req.content else None})
        if req.url.path == "/v1/messages":
            return (messages or (lambda r: httpx.Response(200, json=message_body("نص"))))(req)
        return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error", "message": "no route"}})
    return handler


def real_client(handler, key: str = TEST_KEY, model: str = MODEL) -> "AX.AnthropicClient":
    import anthropic
    c = AX.AnthropicClient(key, model)
    c._client = anthropic.Anthropic(api_key=key, base_url=AX.ANTHROPIC_BASE_URL, max_retries=0, timeout=2.0,
                                    http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return c
