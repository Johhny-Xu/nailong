"""Provider-aware thinking controls; defaults never opt a seat into extra work."""
from urllib.parse import urlsplit

EFFORTS = {"", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}


def is_deepseek(spec):
    host = urlsplit(spec.get("baseUrl") or "").hostname or ""
    return host == "api.deepseek.com" or str(spec.get("model") or "").lower().startswith("deepseek-")


def is_official_openai(spec):
    host = urlsplit(spec.get("baseUrl") or "").hostname or ""
    return not host or host == "api.openai.com"


def validate_changes(row):
    if "reasoning_effort" in row and (not isinstance(row["reasoning_effort"], (str, type(None))) or (row["reasoning_effort"] or "") not in EFFORTS):
        raise ValueError("思考强度无效，请从列表中选择")
    thinking = row.get("thinking")
    if thinking is not None and (not isinstance(thinking, dict) or thinking.get("type") not in ("enabled", "disabled", "adaptive")):
        raise ValueError("thinking 设置无效，请选择默认、开启或关闭")


def openai_parameters(spec):
    thinking = spec.get("thinking")
    mode = thinking.get("type") if isinstance(thinking, dict) else None
    effort = spec.get("reasoning_effort") or ""
    if is_deepseek(spec):
        result = {"thinking": thinking} if isinstance(thinking, dict) else {}
        # A stored effort remains editable, but is inactive while thinking is off.
        if mode != "disabled" and effort:
            if effort == "none":
                result["thinking"] = {"type": "disabled"}
            else:
                result["reasoning_effort"] = effort
        return result
    if is_official_openai(spec):
        # OpenAI has no vendor-specific `thinking` object in Chat Completions.
        if mode == "disabled":
            return {"reasoning_effort": "none"}
        if effort:
            return {"reasoning_effort": effort}
        return {"reasoning_effort": "high"} if mode == "enabled" else {}
    # Preserve the existing contract for other compatible vendors. The UI makes
    # clear that their supported levels depend on the actual service/model.
    result = {"thinking": thinking} if isinstance(thinking, dict) else {}
    if effort and mode != "disabled":
        result["reasoning_effort"] = effort
    return result


def completion_limit_key(spec):
    model = str(spec.get("model") or "").lower()
    return "max_completion_tokens" if is_official_openai(spec) and model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")) else "max_tokens"
