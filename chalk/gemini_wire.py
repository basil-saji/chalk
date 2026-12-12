"""Google GenerateContent request and event translation for Gemini Flash-Lite."""

from copy import deepcopy
import json


def typed_schema(schema):
    result = deepcopy(schema)
    action = result["properties"]["segments"]["items"]["properties"]["actions"]["items"]
    fields = action["properties"]
    fields.pop("args_json")
    action["required"] = [*fields, "args"]
    text, numeric = {"type": "string"}, {"type": "number"}

    def array(items):
        return {"type": "array", "items": items}

    def record(properties, required=()):
        return {"type": "object", "properties": properties, "required": list(required),
                "additionalProperties": False}

    target = record({"type": text, "coordinate_space": text, "bbox": array(numeric), "quote": text,
                     "ids": array(text)}, ("type",))
    params = dict.fromkeys(("id", "kind", "label", "text", "capture_id",
                            "coordinate_space", "color", "style", "function", "layout",
                            "topology", "initial_state"), text)
    params.update(dict.fromkeys(("width", "opacity", "page", "rotation"), numeric))
    params.update(dict.fromkeys(("arrow", "focus", "deterministic"), {"type": "boolean"}))
    params.update(dict.fromkeys(("bbox", "coefficients", "domain", "range"), array(numeric)))
    ends = ("from_id", "from_pin", "to_id", "to_pin")
    params.update(target=target, destination=target, points=array(array(numeric)), rows=array(array(text)),
                  connection=record(dict.fromkeys(ends, text), ends),
                  division=record({"input": text, "output": text, "ratio": numeric},
                                  ("input", "output", "ratio")),
                  nodes=array(record({"id": text, "kind": text, "label": text}, ("id",))),
                  edges=array(record(dict.fromkeys(("from_id", "to_id", "from_pin", "to_pin", "label"), text),
                                     ("from_id", "to_id"))),
                  signals=array(record({"label": text, "states": array(numeric)}, ("label", "states"))))
    fields["args"] = record(params)
    return result


def request_payload(payload):
    generation = {"maxOutputTokens": payload["max_tokens"],
                  "thinkingConfig": {"thinkingLevel": payload["reasoning_effort"].upper()}}
    body = {"contents": [], "generationConfig": generation}
    for message in payload["messages"]:
        if message["role"] == "system":
            system = message["content"].replace("args_json (a JSON-encoded object)", "args (a typed object)")
            body["systemInstruction"] = {"parts": [{"text": system +
                "\nFor connect only, put from_id, from_pin, to_id and to_pin together inside args.connection. "
                "Keep id and optional arrow at the top of args. Put semantic diagram edges in args.edges."}]}
            continue
        content = message["content"]
        parts = []
        for item in ([{"type": "text", "text": content}] if isinstance(content, str) else content):
            if item["type"] == "text":
                parts.append({"text": item["text"]})
            else:
                metadata, data = item["image_url"]["url"].split(",", 1)
                parts.append({"inlineData": {"mimeType": metadata[5:].split(";")[0], "data": data}})
        body["contents"].append({"role": "user", "parts": parts})
    if "response_format" in payload:
        generation.update(responseMimeType="application/json",
                          responseJsonSchema=typed_schema(payload["response_format"]["json_schema"]["schema"]))
    return body


def response_chunk(message):
    candidates = message.get("candidates") or []
    candidate = candidates[0] if candidates else {}
    status = candidate.get("finishReason")
    reason = {"STOP": "stop", "MAX_TOKENS": "length"}.get(status)
    if (status and not reason) or (message.get("promptFeedback") or {}).get("blockReason"):
        reason = "content_filter"
    parts = (candidate.get("content") or {}).get("parts", ())
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    metrics = message.get("usageMetadata") or {}
    usage = {"prompt_tokens": metrics.get("promptTokenCount"),
             "completion_tokens": metrics.get("candidatesTokenCount"),
             "completion_tokens_details": {"reasoning_tokens": metrics.get("thoughtsTokenCount")}} if metrics else {}
    return text, reason, usage


def result(text, reason, usage):
    return {"choices": [{"finish_reason": reason, "message": {"content": text}}], "usage": usage}


def stream(response, on_content, check, interrupted):
    content, usage, finish = [], {}, None
    count = 0
    while True:
        check()
        raw = response.readline(3_000_001)
        if not raw:
            break
        count += len(raw)
        if count > 3_000_000:
            raise ValueError("The Gemini teaching response exceeded Chalk’s size limit.")
        if not raw.startswith(b"data:"):
            continue
        message = json.loads(raw[5:])
        if message.get("error"):
            raise interrupted
        part, reason, metrics = response_chunk(message)
        if part:
            content.append(part)
            on_content(part)
        finish = reason or finish
        usage = metrics or usage
    if finish is None:
        raise interrupted
    return result("".join(content), finish, usage)
