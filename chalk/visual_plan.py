"""Validate model output before the GUI receives a teaching segment."""

from dataclasses import replace
import re

from .diagnostics import visual_trace
from .diagrams import compile_diagram
from .model import DIAGRAM_TOOLS, Object, SHAPES, TERMINALS, prepare


REQUIRED = {
    "draw_shape": ("kind",), "draw_component": ("kind",),
    "draw_path": ("points",), "draw_waveform": ("points",), "plot_graph": ("points",),
    "draw_table": ("rows",), "write": ("text",), "write_math": ("text",), "write_code": ("text",),
    "annotate": ("kind", "target"), "connect": ("from_id", "from_pin", "to_id", "to_pin"),
    "draw_circuit": ("nodes", "edges"), "draw_logic_circuit": ("nodes", "edges"),
    "draw_flowchart": ("nodes", "edges"), "draw_state_machine": ("nodes", "edges"),
    "draw_timing_diagram": ("signals",),
}


class AwaitingEndpoint(ValueError):
    pass


def exact_text_mark(question):
    match = re.fullmatch(
        r'\s*(?:please\s+)?(highlight|underline|circle)(?:\s+(?:just|only))?'
        r'(?:\s+(?:the\s+)?(?:word|line|sentence|phrase|paragraph))?\s*'
        r'["“]([^"”]{1,180})["”](?:\s+on\s+(?:the\s+)?screen)?[.!?]?\s*',
        question, re.IGNORECASE)
    return (match[1].lower(), match[2]) if match else None


def component_name(value, choices):
    if not isinstance(value, str):
        return None
    word = re.sub(r"[- ]+", "_", value.strip().lower())
    if word in choices:
        return word
    if f"{word}_flip_flop" in choices:
        return f"{word}_flip_flop"
    return None


def requested_visual(question, has_scene=False):
    for phrase in re.split(r"[.!?;\n]", question.casefold()):
        if re.search(r"\b(don't|do not|without|avoid|no need to)\b", phrase):
            continue
        if re.search(r"\b(draw|sketch|plot|highlight|underline|annotate|circle|"
                     r"mark|erase|write (?:the |some )?(?:code|equations?))\b", phrase):
            return True
        if re.search(r"\bpoint (?:at|to|out)\b|\bline[- ]by[- ]line\b|"
                     r"\b(?:show|make|construct|create|give|add)\b.{0,30}\bdiagram\b", phrase):
            return True
        if has_scene and re.search(r"(?:^|\band\s+)(?:please\s+)?(?:add|remove|move|connect|"
                                   r"rotate|label|extend|replace)\s+", phrase.lstrip()):
            return True
    return False


def validation_reason(exc):
    if isinstance(exc, KeyError):
        return "Required parameter, object or terminal is missing"
    if type(exc) is ValueError and exc.args and type(exc.args[0]) is str:
        # These are static messages raised by Chalk's validators.
        return exc.args[0]
    return type(exc).__name__


class VisualPlan:
    def __init__(self, context):
        self.main_capture = None
        self.screen_available = context.get("screen_marks_available") is not False
        self.scenes = {True: {}, False: {}}
        self.accepted = 0
        self.failures = []
        self.pending = []
        self.handles = {True: set(), False: set()}
        self.question = context.get("question", "")
        for overlay, collection in ((True, "overlay"), (False, "whiteboard")):
            for item in context.get(collection, ()):
                obj = Object(item["id"], item["kind"], tuple(item["rect"]),
                             rotation=item.get("rotation", 0), owner=item.get("owner", "teacher"),
                             capture_id=item.get("capture_id", ""), ends=tuple(item.get("ends", ())))
                self.scenes[overlay][obj.id] = obj

    def stage(self, segment, frames):
        if self.main_capture is None:
            self.main_capture = next(iter(frames), None)
        actions = []
        pending, self.pending = self.pending, []
        candidates = [*segment.actions, *pending]
        for original in sorted(candidates, key=lambda action: action.tool == "connect"):
            overlay = original.surface == "overlay"
            objects = self.scenes[overlay].copy()
            issued = self.handles[overlay].copy()
            try:
                args = dict(original.args)
                if original.tool == "draw_circuit" and re.search(
                        r"\bclosed (?:loop|return path|circuit)\b", self.question, re.IGNORECASE):
                    args["topology"] = "closed_loop"
                if overlay and original.tool != "set_surface":
                    if not self.screen_available:
                        raise ValueError("Screen source unavailable")
                    if "capture_id" not in args and len(frames) == 1:
                        args["capture_id"] = self.main_capture
                choices = {"draw_shape": SHAPES, "draw_component": TERMINALS}.get(original.tool)
                if choices and isinstance(args.get("kind"), str):
                    args["kind"] = component_name(args["kind"], choices) or args["kind"]
                if original.tool == "draw_component" and "kind" not in args:
                    candidate = component_name(args.get("label"), TERMINALS)
                    if candidate:
                        args["kind"] = candidate
                if original.tool == "connect":
                    if isinstance(args.get("connection"), dict):
                        for field in REQUIRED["connect"]:
                            if field in args["connection"] and field not in args:
                                args[field] = args["connection"][field]
                    for object_key, pin_key in (("from_id", "from_pin"), ("to_id", "to_pin")):
                        reference = args.get(object_key)
                        if not isinstance(reference, str):
                            continue
                        if reference not in objects:
                            same = [key for key in objects if key.casefold() == reference.casefold()]
                            if len(same) == 1:
                                reference = args[object_key] = same[0]
                        if reference not in objects:
                            raise AwaitingEndpoint(f"Connection {object_key} does not reference an existing object")
                        terminals = TERMINALS.get(objects[reference].kind, {})
                        if pin_key not in args and len(terminals) == 1:
                            args[pin_key] = next(iter(terminals))
                        if isinstance(args.get(pin_key), str) and args[pin_key].casefold() in terminals:
                            args[pin_key] = args[pin_key].casefold()
                for field in REQUIRED.get(original.tool, ()):
                    if field not in args:
                        raise ValueError(f"Missing required field {field}")
                if overlay and original.tool == "annotate" and args["kind"] in ("highlight", "underline"):
                    quotes = re.findall(r'["“]([^"”]{1,180})["”]', self.question)
                    if len(quotes) == 1 and args["target"].get("type") == "visual_region":
                        frame = frames.get(args.get("capture_id"))
                        if frame:
                            target = {"type": "ocr", "quote": quotes[0]}
                            try:
                                frame.text_boxes(target)
                            except ValueError:
                                pass
                            else:
                                args["target"] = target
                action = replace(original, args=args, anchor="" if original in pending else original.anchor)
                if args != original.args:
                    visual_trace("normalised", action)
                expanded = compile_diagram(action, frames) if action.tool in DIAGRAM_TOOLS else (action,)
                for step in expanded:
                    key = step.args.get("id")
                    editing = step.tool in ("erase", "animate", "transform")
                    if not overlay and key in objects and key not in issued and not editing:
                        # Runtime reserves a new ID when a new board object reuses an old name.
                        objects.pop(key)
                    obj = prepare(step, objects, frames)
                    if step.tool == "erase":
                        objects = {name: old for name, old in objects.items()
                                   if name != key and key not in old.ends[::2]}
                    elif obj is not None and step.tool != "animate":
                        objects[key] = obj
                        issued.add(key)
                    visual_trace("validated", step, rect=obj.rect if obj else None)
            except AwaitingEndpoint:
                self.pending.append(original)
                continue
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
                reason = validation_reason(exc)
                visual_trace("validation_rejected", original, reason=reason)
                self.failures.append({"tool": original.tool, "surface": original.surface, "reason": reason,
                                      "action": original.args})
                continue
            self.scenes[overlay], self.handles[overlay] = objects, issued
            actions.extend(expanded)
            self.accepted += sum(step.tool != "set_surface" for step in expanded)
            self.failures = [failure for failure in self.failures if (
                failure["tool"], failure["surface"], failure["action"].get("id")) != (
                    original.tool, original.surface, original.args.get("id"))]
        if not actions:
            visual_trace("speech_only")
        return replace(segment, actions=tuple(actions))

    def finalize(self):
        for action in self.pending:
            self.failures.append({"tool": action.tool, "surface": action.surface,
                                  "reason": "Connection endpoint did not appear in the plan",
                                  "action": action.args})
        count = len(self.pending)
        self.pending.clear()
        return count
