"""Select useful study context while retaining the complete local grounding indexes."""

import re


COMMON = frozenset("a an and are as about be can could do does for from give how i in is it me "
                   "of on or please show tell the this that to what when where which with you".split())


def terms(text):
    return set(re.findall(r"[\w]+", text.casefold())) - COMMON


def overlap(box, selection):
    return selection and min(box[2], selection[2]) > max(box[0], selection[0]) and (
        min(box[3], selection[3]) > max(box[1], selection[1]))


def compact_ocr(entries, context):
    question = terms(context.get("question", ""))
    selection = context.get("selection")
    if not selection and context.get("cursor"):
        x, y = context["cursor"]
        selection = (x-40, y-36, x+40, y+36)
    lines = [entry for entry in entries if entry["id"].startswith("l")]

    def rank(entry):
        return 4*bool(overlap(entry["bbox"], selection)) + len(terms(entry.get("text", "")) & question)

    keep = {entry["id"] for entry in sorted(lines, key=rank, reverse=True)[:44]}
    packed = [{**entry, "bbox": [round(n) for n in entry["bbox"]]} for entry in lines if entry["id"] in keep]
    word_entries = [entry for entry in entries if entry["id"].startswith("w")]
    for entry in sorted(word_entries, key=rank, reverse=True):
        ident = entry["id"]
        if len(packed) >= len(keep)+48:
            break
        if rank(entry) and "l"+ident[1:].split("_", 1)[0] in keep:
            packed.append({**entry, "bbox": [round(n) for n in entry["bbox"]]})
    packed.extend({"id": entry["id"], "lines": entry["lines"]} for entry in entries
                  if entry.get("lines") and len(entry["lines"]) > 1 and all(key in keep for key in entry["lines"]))
    return packed


def relevant_entries(entries, question, baseline=12, maximum=32):
    if len(entries) <= baseline:
        return entries
    keys = terms(question)
    index = {item["id"]: item for item in entries}
    order = sorted(reversed(entries), key=lambda item: len(keys & terms(
        " ".join((item["id"], item["kind"], item.get("label", ""))))), reverse=True)
    selected = set()
    for item in order:
        deps = set(item.get("ends", ())[::2])
        if not deps <= index.keys() or len(selected | deps | {item["id"]}) > maximum:
            continue
        selected.update(deps | {item["id"]})
        if len(selected) >= baseline:
            break
    # Include the neighboring wires for an already selected set of nodes.
    for item in reversed(entries):
        endpoints = set(item.get("ends", ())[::2])
        if len(selected) >= maximum:
            break
        if endpoints and endpoints <= selected:
            selected.add(item["id"])
    return [item for item in entries if item["id"] in selected]


def compact_context(context):
    question = context.get("question", "")
    result = {key: value for key, value in context.items() if value and key != "recent_actions"}
    if "screen_marks_available" in context:
        result["screen_marks_available"] = context["screen_marks_available"]
    for name in ("whiteboard", "overlay"):
        if name in result:
            result[name] = relevant_entries(result[name], question)
    history = context.get("history", [])
    newest = len(history)-4
    keywords = terms(question)
    result["history"] = [{"role": item["role"], "text": item["text"][:340]}
                         for index, item in enumerate(history) if index >= newest
                         or len(keywords & terms(item["text"])) >= 2][-6:]
    if context.get("recent_actions"):
        result["recent_actions"] = [{"tool": item["tool"], "id": item["id"]}
                                    for item in context["recent_actions"][-4:]]
    return result
