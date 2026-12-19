import json

WITHHELD = "[Duo withheld this content because it contained a protected local value.]"
REDACTED = "[Duo redacted a protected local value]"
CONTINUE_AFTER_SUMMARY = "Continue from the conversation summary above."


def normalize_tool_history(items):
    """Turn unmatched tool outputs into user messages for stateless DeepSeek.

    Codex can deliver cross-agent messages as function_call_output items with
    no call_id.  DeepSeek's thinking mode rejects that shape when tools are
    present, asking for prior reasoning_text that never existed.  An output
    whose call is not in the forwarded history has the same problem.
    """
    calls = set()
    out = []
    for item in items:
        kind = item.get("type", "message")
        if kind in ("function_call", "custom_tool_call"):
            call_id = item.get("call_id")
            if call_id:
                calls.add(call_id)
            out.append(item)
            continue
        if kind in ("function_call_output", "custom_tool_call_output"):
            call_id = item.get("call_id")
            if call_id in calls:
                out.append(item)
                continue
            output = item.get("output")
            if isinstance(output, list):
                content = output
            elif isinstance(output, str):
                content = [{"type": "input_text", "text": output}]
            else:
                content = [{"type": "input_text", "text": json.dumps(output, ensure_ascii=False)}]
            out.append({"type": "message", "role": "user", "content": content})
            continue
        out.append(item)
    return out


def ensure_continuation_turn(body):
    """Give DeepSeek a valid user turn after a restored compaction summary.

    DeepSeek requires reasoning_text when a tool-enabled thinking request ends
    on an assistant message.  Duo restores the encrypted compaction checkpoint
    as an assistant summary, but Codex expects the model to continue without a
    separate user message.  A neutral user continuation satisfies the API
    contract without inventing reasoning content or changing saved history.
    """
    items = body.get("input")
    if not isinstance(items, list) or not items or not body.get("tools"):
        return
    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict) and reasoning.get("effort") == "none":
        return
    last = items[-1]
    if last.get("type", "message") != "message" or last.get("role") != "assistant":
        return
    items.append(
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": CONTINUE_AFTER_SUMMARY}],
        }
    )


def encode_body(body, guards):
    # Only inspect individual records on a hit. Never modify the original
    # conversation. A matching tool result can contain other private data too.
    needles = {s for v in guards if v for s in (v, json.dumps(v, ensure_ascii=False)[1:-1])}

    def dump(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    def protected(raw):
        return any(s in raw for s in needles)

    def redact(text):
        for needle in sorted(needles, key=len, reverse=True):
            text = text.replace(needle, REDACTED)
        return text

    raw = dump(body)
    if not protected(raw):
        return raw.encode()
    if isinstance(body.get("input"), list):
        for item in body["input"]:
            kind = item.get("type", "message")
            field = {
                "function_call_output": "output",
                "custom_tool_call_output": "output",
                "function_call": "arguments",
                "custom_tool_call": "input",
                "message": "content",
            }.get(kind)
            if field and field in item and protected(dump(item[field])):
                if kind == "function_call":
                    item[field] = dump({"withheld": WITHHELD})
                elif kind == "message":
                    # Preserve constraints in the surrounding message.
                    content = item[field]
                    if isinstance(content, str):
                        item[field] = redact(content)
                    elif isinstance(content, list):
                        item[field] = [
                            dict(part, text=redact(part["text"]))
                            if isinstance(part, dict) and isinstance(part.get("text"), str)
                            else part
                            for part in content
                        ]
                else:
                    item[field] = WITHHELD
    raw = dump(body)
    if protected(raw):
        raise ValueError(
            "A protected local value remains outside removable history. This request was not sent to DeepSeek."
        )
    return raw.encode()
