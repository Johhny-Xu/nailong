"""Streaming chat for OpenAI-compatible and Anthropic APIs.

Images are optional PNG bytes, already resized by the caller. A missing key or
provider "fake" returns no text so a demo match can keep the scripted brain.
Real matches must not treat that as a played result.
"""
import json
from contextlib import closing
import time
import urllib.error
import urllib.request
import reasoning
import model_wait

OPENAI_URL = "https://api.openai.com/v1/chat/completions"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"


class ModelError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def complete(spec, system, user, timeout=25, max_tokens=None, image_png=None):
    reply = converse(spec, system, user, timeout=timeout, max_tokens=max_tokens, image_png=image_png)
    return reply.get("text")


def converse(spec, system, user, timeout=50, max_tokens=None, image_png=None, on_delta=None, checkpoint=None):
    spec = spec or {}
    provider = (spec.get("provider") or "fake").lower()
    key = spec.get("apiKey") or ""
    started = time.time()
    if provider in ("fake", "") or not key:
        return {"text": None, "prompt": 0, "completion": 0, "ms": 0}
    model = spec.get("model") or ""
    image = _b64(image_png)
    if provider == "anthropic":
        text, usage = _anthropic(spec, model, key, system, user, timeout, max_tokens or 800, image, on_delta, checkpoint)
    else:
        text, usage = _openai(spec, model, key, system, user, timeout, max_tokens, image, on_delta, checkpoint)
    usage["ms"] = int((time.time() - started) * 1000)
    usage["text"] = text or None
    return usage


def _b64(image_png):
    if not image_png:
        return None
    import base64
    return base64.b64encode(image_png).decode("ascii")


def _openai(spec, model, key, system, user, timeout, max_tokens, image, on_delta=None, checkpoint=None):
    base = (spec.get("baseUrl") or OPENAI_URL).rstrip("/")
    if not base.endswith("/chat/completions"):
        base = base + "/chat/completions"
    content = user
    if image:
        content = [
            {"type": "text", "text": user},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}},
        ]
    payload = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
    }
    if max_tokens:
        payload[reasoning.completion_limit_key(spec)] = max_tokens
    payload.update(reasoning.openai_parameters(spec))
    return _read_sse(base, payload, {"Authorization": "Bearer " + key}, timeout, _openai_delta, _openai_usage, on_delta, checkpoint)


def _anthropic(spec, model, key, system, user, timeout, max_tokens, image, on_delta=None, checkpoint=None):
    base = spec.get("baseUrl") or ANTHROPIC_URL
    content = [{"type": "text", "text": user}]
    if image:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": image},
        })
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "stream": True,
        "system": system,
        "messages": [{"role": "user", "content": content}],
    }
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return _read_sse(base, payload, headers, timeout, _anthropic_delta, _anthropic_usage, on_delta, checkpoint)


def _openai_delta(event):
    try:
        return event["choices"][0]["delta"].get("content") or ""
    except (KeyError, IndexError, TypeError):
        return ""


def _openai_usage(event, usage):
    block = event.get("usage") or {}
    if block.get("prompt_tokens"):
        usage["prompt"] = int(block.get("prompt_tokens") or 0)
    if block.get("completion_tokens"):
        usage["completion"] = int(block.get("completion_tokens") or 0)


def _anthropic_delta(event):
    if event.get("type") != "content_block_delta":
        return ""
    return (event.get("delta") or {}).get("text") or ""


def _anthropic_usage(event, usage):
    kind = event.get("type")
    if kind == "message_start":
        block = ((event.get("message") or {}).get("usage") or {})
        usage["prompt"] = int(block.get("input_tokens") or usage["prompt"])
    elif kind == "message_delta":
        block = event.get("usage") or {}
        usage["completion"] = int(block.get("output_tokens") or usage["completion"])


def _read_sse(url, payload, headers, timeout, take, usage_of, on_delta=None, checkpoint=None):
    data = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json"}
    req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    chunks = []
    usage = {"prompt": 0, "completion": 0}
    try:
        source = closing(model_wait.lines(req, timeout, checkpoint)) if checkpoint else urllib.request.urlopen(req, timeout=timeout)
        with source as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                blob = line[5:].strip()
                if blob == "[DONE]":
                    break
                try:
                    event = json.loads(blob)
                except json.JSONDecodeError:
                    continue
                usage_of(event, usage)
                piece = take(event)
                if on_delta:
                    delta = (event.get("choices") or [{}])[0].get("delta") or event.get("delta") or {}
                    visible = delta.get("reasoning_content") or delta.get("thinking") or piece
                    if visible:
                        on_delta(visible)
                if piece:
                    chunks.append(piece)
    except urllib.error.HTTPError as ex:
        raise _http_error(ex) from None
    except TimeoutError:
        raise ModelError("timeout", "model timeout") from None
    except urllib.error.URLError:
        raise ModelError("network", "model unreachable") from None
    return "".join(chunks).strip(), usage


def _http_error(ex):
    code = ex.code
    if code in (401, 403):
        return ModelError("auth", "model http %s" % code)
    if code == 429:
        return ModelError("rate", "model http 429")
    if code in (402, 404):
        return ModelError("fatal", "model http %s" % code)
    if code >= 500:
        return ModelError("server", "model http %s" % code)
    return ModelError("fatal", "model http %s" % code)


def parse_json_object(text):
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[:cleaned.rfind("```")]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    blob = cleaned[start:end + 1]
    try:
        value = json.loads(blob)
    except json.JSONDecodeError:
        blob = blob.replace("\n", " ")
        try:
            value = json.loads(blob)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None
