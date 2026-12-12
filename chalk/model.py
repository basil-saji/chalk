from dataclasses import dataclass, replace
from functools import lru_cache
import math
import re

from .diagnostics import visual_trace


BOARD_SIZE = (1000, 650)
COLORS = {"ink": "#26323c", "red": "#da4147", "blue": "#237edb",
          "green": "#17875d", "yellow": "#f4c52b", "violet": "#8654cc",
          "white": "#ffffff"}
SHAPES = frozenset("""line dashed_line arrow double_arrow circle ellipse rectangle
triangle polygon curve bracket highlight underline pointer spotlight""".split())
LINE_KINDS = frozenset(("line", "dashed_line", "arrow", "double_arrow", "wire"))
MAX_SEGMENTS = 32
MAX_ACTIONS = 48
# Terminals use fractions of the component's own bounding rectangle.
TERMINALS = {
    "resistor": {"a": (0, .5), "b": (1, .5)},
    "capacitor": {"a": (0, .5), "b": (1, .5)},
    "inductor": {"a": (0, .5), "b": (1, .5)},
    "voltage_source": {"positive": (0, .5), "negative": (1, .5)},
    "ground": {"in": (.5, 0)},
    "wire": {"a": (0, .5), "b": (1, .5)},
    "and": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "or": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "not": {"in": (0, .5), "out": (1, .5)},
    "nand": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "nor": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "xor": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "xnor": {"a": (0, .32), "b": (0, .68), "out": (1, .5)},
    "buffer": {"in": (0, .5), "out": (1, .5)},
    "sr_flip_flop": {"s": (0, .25), "clk": (0, .5), "r": (0, .75), "q": (1, .25), "nq": (1, .75)},
    "jk_flip_flop": {"j": (0, .25), "clk": (0, .5), "k": (0, .75), "q": (1, .25), "nq": (1, .75)},
    "d_flip_flop": {"d": (0, .3), "clk": (0, .7), "q": (1, .25), "nq": (1, .75)},
    "t_flip_flop": {"t": (0, .3), "clk": (0, .7), "q": (1, .25), "nq": (1, .75)},
    "flip_flop": {"d": (0, .3), "clk": (0, .7), "q": (1, .3), "nq": (1, .7)},
    "flow_node": {"in": (.5, 0), "out": (.5, 1), "left": (0, .5), "right": (1, .5)},
    "fsm_state": {"in": (0, .5), "out": (1, .5)},
    "axes": {}, "number_line": {},
}
DIAGRAM_TOOLS = frozenset(("draw_circuit", "draw_logic_circuit", "draw_flowchart",
                           "draw_state_machine", "draw_timing_diagram", "draw_function_graph"))
TOOLS = DIAGRAM_TOOLS | frozenset("""draw_shape draw_component draw_path connect write write_math write_code
draw_waveform plot_graph draw_table annotate transform erase animate set_surface""".split())


def number(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Numeric value outside its allowed range")
    return float(value)


def vector(value, count, low=0, high=1000):
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"Expected {count} coordinates")
    return tuple(number(v, low, high) for v in value)


def bbox(value):
    x0, y0, x1, y1 = vector(value, 4)
    if x0 >= x1 or y0 >= y1:
        raise ValueError("Expected a nonempty ordered rectangle")
    return x0, y0, x1, y1


def box_map(box, destination):
    x, y, w, h = destination
    a, b, c, d = bbox(box)
    return x + a*w/1000, y + b*h/1000, x + c*w/1000, y + d*h/1000


def union(boxes):
    return tuple(f(b[i] for b in boxes) for i, f in enumerate((min, min, max, max)))


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value):
        raise ValueError("Invalid object identifier")
    return value


def string(value, limit=250):
    if not isinstance(value, str) or len(value) > limit or any(
            (ord(ch) < 32 and ch != "\n") or 0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise ValueError("Invalid text")
    return value


def colour(value):
    value = string(value, 16)
    if value in COLORS:
        return COLORS[value]
    if re.fullmatch(r"#[a-fA-F0-9]{6}", value):
        return value
    raise ValueError("Invalid colour")


def code_text(raw):
    if isinstance(raw, str):
        raw = raw.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    text = string(raw, 8000)
    if not text.strip():
        raise ValueError("Missing text")
    return text


@dataclass(frozen=True)
class Frame:
    id: str
    monitor: str
    logical_size: tuple
    pixels: tuple  # left, top, width, height, in physical desktop pixels
    # Region in the logical overlay represented by this image.
    region: tuple
    ocr: tuple = ()

    def quoted_boxes(self, quote):
        needle = string(quote, 700).casefold().split()
        if not needle:
            raise ValueError("Missing exact OCR quote")
        found = set()
        words = {}
        for item in self.ocr:
            key, text = item["id"], item.get("text", "")
            if key.startswith("w") and "_" in key:
                line = "l" + key[1:].split("_", 1)[0]
                words.setdefault(line, []).append(item)
            elif key.startswith(("l", "r")) and text.casefold().split() == needle:
                boxes = self.text_boxes({"ids": [key]})
                found.add(boxes)
        groups = [item["lines"] for item in self.ocr if item["id"].startswith("r") and item.get("lines")]
        groups.extend([line] for line in words if not any(line in group for group in groups))
        for group in groups:
            tokens = [(line, item) for line in group for item in words.get(line, ())]
            for offset in range(len(tokens)-len(needle)+1):
                window = tokens[offset:offset+len(needle)]
                if [item["text"].casefold() for _, item in window] != needle:
                    continue
                slices = {}
                for line, item in window:
                    slices.setdefault(line, []).append(item["bbox"])
                native = [union(boxes) for boxes in slices.values()]
                mapped = tuple(box_map(box, self.region) for box in native)
                found.add(mapped)
        if len(found) != 1:
            raise ValueError("OCR quote is absent or ambiguous")
        return next(iter(found))

    def text_boxes(self, target):
        ids = target.get("ids")
        if ids is None and target.get("quote") is not None:
            return self.quoted_boxes(target["quote"])
        if not isinstance(ids, list) or not 1 <= len(ids) <= 120:
            raise ValueError("Missing OCR identifiers")
        index = {item["id"]: item for item in self.ocr}
        boxes = {}
        for key in ids:
            item = index.get(identifier(key))
            if item is None:
                raise ValueError("Unknown OCR reference")
            for line in item.get("lines", [key]):
                boxes[line] = box_map(index[line]["bbox"], self.region)
        return tuple(boxes.values())

    def ground(self, target):
        kind = target.get("type")
        if kind == "ocr":
            return union(self.text_boxes(target))
        elif kind == "visual_region":
            box = normalized_box(target["bbox"], target.get("coordinate_space"))
            bbox(box)
        else:
            raise ValueError("Invalid annotation target")
        return box_map(box, self.region)


def normalized_box(value, space):
    coordinates = vector(value, 4)
    if space == "normalized_1000":
        return coordinates
    if space == "gemini_1000":
        ymin, xmin, ymax, xmax = coordinates
        return xmin, ymin, xmax, ymax
    raise ValueError("Unknown coordinate convention")


@dataclass(frozen=True)
class Object:
    id: str
    kind: str
    rect: tuple
    color: str = COLORS["ink"]
    width: float = 3.0
    opacity: float = 1.0
    rotation: float = 0.0
    label: str = ""
    points: tuple = ()
    cells: tuple = ()
    ends: tuple = ()
    owner: str = "teacher"
    capture_id: str = ""
    areas: tuple = ()
    focus: bool = False
    line_direction: tuple = (1, 1)
    note: bool = False
    handwritten: bool = False


def terminal(obj, name):
    try:
        u, v = TERMINALS[obj.kind][name]
    except KeyError as exc:
        raise ValueError("Component has no such terminal") from exc
    x, y, w, h = obj.rect
    angle = math.radians(obj.rotation)
    dx, dy = (u-.5)*w, (v-.5)*h
    return (x+w/2 + dx*math.cos(angle)-dy*math.sin(angle),
            y+h/2 + dx*math.sin(angle)+dy*math.cos(angle))


def endpoints(obj, objects):
    first_id, first_pin, last_id, last_pin = obj.ends
    return terminal(objects[first_id], first_pin), terminal(objects[last_id], last_pin)


def wire_polyline(obj, objects):
    """Route ordinary wires outside component bodies, including feedback links."""
    first_id, first_pin, last_id, last_pin = obj.ends
    first, last = objects[first_id], objects[last_id]
    start, end = endpoints(obj, objects)

    def stub(component, pin, point):
        u, v = TERMINALS[component.kind][pin]
        angle = math.radians(component.rotation)
        dx, dy = u-.5, v-.5
        dx, dy = dx*math.cos(angle)-dy*math.sin(angle), dx*math.sin(angle)+dy*math.cos(angle)
        if abs(dx) >= abs(dy):
            return point[0]+math.copysign(12, dx), point[1]
        return point[0], point[1]+math.copysign(12, dy)

    a, b = stub(first, first_pin, start), stub(last, last_pin, end)
    limits = (min(a[0], b[0])-80, min(a[1], b[1])-90, max(a[0], b[0])+80, max(a[1], b[1])+90)
    rectangles = []
    for item in objects.values():
        if not TERMINALS.get(item.kind) or item.kind == "wire":
            continue
        x, y, w, h = item.rect
        if item.id not in (first_id, last_id) and (
                x+w < limits[0] or x > limits[2] or y+h < limits[1] or y > limits[3]):
            continue
        rectangles.append((x-3, y-3, x+w+3, y+h+3))

    return (start, *_wire_route(a, b, tuple(rectangles)), end)


@lru_cache(maxsize=256)
def _wire_route(a, b, rectangles):
    x_lanes = {a[0], b[0], (a[0]+b[0])/2}
    y_lanes = {a[1], b[1], (a[1]+b[1])/2}
    for left, top, right, bottom in rectangles:
        x_lanes.update((left-9, right+9))
        y_lanes.update((top-9, bottom+9))

    routes = [(a, (x, a[1]), (x, b[1]), b) for x in x_lanes]
    routes += [(a, (a[0], y), (b[0], y), b) for y in y_lanes]

    def score(route):
        crossings = distance = 0
        for (x1, y1), (x2, y2) in zip(route, route[1:]):
            if (x1, y1) == (x2, y2):
                continue
            distance += abs(x1-x2)+abs(y1-y2)
            for left, top, right, bottom in rectangles:
                if x1 == x2:
                    crossings += left < x1 < right and min(y1, y2) < bottom and max(y1, y2) > top
                else:
                    crossings += top < y1 < bottom and min(x1, x2) < right and max(x1, x2) > left
        return crossings, distance, route

    return min(routes, key=score)


class Scene:
    def __init__(self):
        self.objects = {}
        self.past = []
        self.future = []

    def commit(self, objects):
        if objects != self.objects:
            self.past = (self.past + [self.objects])[-100:]
            self.objects = objects
            self.future.clear()

    def put(self, obj):
        self.commit({**self.objects, obj.id: obj})

    def remove(self, key):
        self.commit({k: obj for k, obj in self.objects.items()
                     if k != key and (not obj.ends or key not in obj.ends[::2])})

    def clear(self):
        self.commit({})

    def undo(self):
        if self.past:
            self.future.append(self.objects)
            self.objects = self.past.pop()

    def redo(self):
        if self.future:
            self.past.append(self.objects)
            self.objects = self.future.pop()


@dataclass(frozen=True)
class Action:
    tool: str
    surface: str
    args: dict
    duration: int
    anchor: str = ""
    delay_ms: int = 0


@dataclass(frozen=True)
class Segment:
    speech: str
    actions: tuple


def parse_plan(data):
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise ValueError("SubQ did not return teaching segments")
    if not 1 <= len(data["segments"]) <= MAX_SEGMENTS:
        raise ValueError("Unexpected number of teaching segments")
    segments = []
    rejected = 0
    for segment in data["segments"]:
        speech = string(segment["speech"], 600).strip()
        if not speech or not isinstance(segment.get("actions"), list):
            raise ValueError("Invalid narration segment")
        actions = []
        items = segment["actions"]
        rejected += max(0, len(items)-MAX_ACTIONS)
        for item in items[:MAX_ACTIONS]:
            try:
                tool = item["tool"]
                surface = item["surface"]
                if tool not in TOOLS or surface not in ("overlay", "whiteboard", "fullscreen"):
                    raise ValueError("Unknown drawing operation")
                args = item["args"]
                if not isinstance(args, dict):
                    raise ValueError("Action parameters must be an object")
                if tool != "set_surface":
                    identifier(args["id"])
                duration = int(number(item["duration_ms"], 0, 2500))
                anchor = string(item.get("anchor", ""), 240)
                parsed = Action(tool, surface, args, duration, anchor)
                visual_trace("parsed", parsed)
                actions.append(parsed)
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError) as exc:
                visual_trace("parse_rejected", reason=type(exc).__name__)
                rejected += 1
        segments.append(Segment(speech, tuple(actions)))
    return tuple(segments), rejected


def prepare(action, objects, frames, board_page=0):
    """Validate an action against the current state before it can affect a canvas."""
    tool, surface, args = action.tool, action.surface, action.args
    if tool == "set_surface":
        return None
    overlay = surface == "overlay"
    capture_id = ""
    frame = None
    if overlay:
        capture_id = args.get("capture_id")
        if not isinstance(capture_id, str) or capture_id not in frames:
            raise ValueError("Missing or unknown capture identifier")
        frame = frames[capture_id]
    key = identifier(args["id"])
    if tool in ("erase", "transform", "animate"):
        obj = objects[key]
        if obj.owner != "teacher":
            raise ValueError("Teacher actions cannot edit student objects")
        if bool(obj.capture_id) != overlay:
            raise ValueError("Object belongs to another surface")
        if tool == "transform":
            if obj.ends:
                raise ValueError("Move the components attached to this connector")
            page = board_page + int(number(args["page"], 0, 99)) if "page" in args else max(
                0, int(obj.rect[1]//BOARD_SIZE[1]))
            linear = obj.kind in LINE_KINDS
            raw = screen_box(args) if overlay and "bbox" in args else args.get("bbox")
            rect = obj.rect
            if raw is not None or "target" in args:
                rect = screen_rect(frame, args, linear) if overlay else board_rect(raw, linear=linear, page=page)
            rotation = number(args.get("rotation", obj.rotation), -360, 360)
            if overlay and (obj.areas or obj.points and obj.kind == "arrow"):
                raise ValueError("Redraw grounded annotation geometry instead of transforming it")
            return replace(obj, rect=rect, capture_id=capture_id,
                           line_direction=line_direction(raw) if linear and raw is not None else obj.line_direction,
                           rotation=rotation)
        return replace(obj, capture_id=capture_id)
    if key in objects:
        raise ValueError("Duplicate drawing identifier")

    kind, rect, points, cells, ends, areas = tool, (0, 0, 0, 0), (), (), (), ()
    direction = (1, 1)
    label = string(args.get("label", ""))
    rotation = number(args.get("rotation", 0), -360, 360)
    if tool == "write_code" and surface == "overlay":
        if args["target"].get("type") != "visual_region":
            raise ValueError("On-screen code needs an empty visual region")
        x, y, right, bottom = frames[capture_id].ground(args["target"])
        rect = (x, y, right-x, bottom-y)
        kind, label, rotation = "code", code_text(args["text"]), 0
    elif tool == "annotate":
        if surface != "overlay":
            raise ValueError("Annotations must reference the screen overlay")
        x, y, right, bottom = frames[capture_id].ground(args["target"])
        rect = (x, y, right-x, bottom-y)
        kind = args["kind"]
        if kind not in ("circle", "highlight", "underline", "pointer", "spotlight",
                        "cross_out", "text", "arrow"):
            raise ValueError("Unsupported annotation")
        if kind == "arrow":
            a, b, c, d = frames[capture_id].ground(args["destination"])
            points = ((x+rect[2]/2, y+rect[3]/2), ((a+c)/2, (b+d)/2))
        if kind in ("highlight", "underline") and args["target"].get("type") == "ocr":
            areas = frames[capture_id].text_boxes(args["target"])
        if kind == "text" and not label.strip():
            raise ValueError("Missing note text")
        rotation = 0
    elif tool == "connect":
        ends = tuple(identifier(args[name]) for name in ("from_id", "from_pin", "to_id", "to_pin"))
        if ends[:2] == ends[2:]:
            raise ValueError("A connection needs two distinct terminals")
        endpoints(Object(key, kind, rect, ends=ends), objects)
        if overlay and any(not objects[ref].capture_id for ref in ends[::2]):
            raise ValueError("Connector terminals belong to another surface")
        kind = "transition" if args.get("arrow") is True else "connect"
    else:
        if tool in ("draw_shape", "draw_component"):
            kind = args["kind"]
            if kind not in (SHAPES if tool == "draw_shape" else TERMINALS):
                raise ValueError("Unknown kind of shape or component")
        page = board_page + int(number(args.get("page", 0), 0, 99))
        linear = kind in LINE_KINDS
        rect = screen_rect(frame, args, linear) if overlay else board_rect(args["bbox"], linear=linear, page=page)
        if linear and "bbox" in args:
            direction = line_direction(screen_box(args) if overlay else args["bbox"])
        if tool in ("draw_path", "draw_waveform", "plot_graph") or kind in ("polygon", "curve"):
            minimum = 3 if kind == "polygon" else 2
            raw = args["points"]
            if not isinstance(raw, list) or not minimum <= len(raw) <= 160:
                raise ValueError("Invalid number of drawing points")
            points = tuple(vector(p, 2) for p in raw)
            if tool in ("draw_waveform", "plot_graph") and any(
                    a[0] > b[0] for a, b in zip(points, points[1:])):
                raise ValueError("Graph samples must be sorted by x")
        if tool in ("write", "write_math", "write_code"):
            raw = args["text"]
            label = code_text(raw) if tool == "write_code" else string(raw, 1000)
            if not label.strip():
                raise ValueError("Missing text")
            kind = {"write": "text", "write_math": "math", "write_code": "code"}[tool]
        if tool == "draw_table":
            raw = args["rows"]
            if not isinstance(raw, list) or not 1 <= len(raw) <= 12:
                raise ValueError("Invalid table rows")
            if not all(isinstance(r, list) and 1 <= len(r) == len(raw[0]) <= 8 for r in raw):
                raise ValueError("Table rows need equal column counts")
            cells = tuple(tuple(string(str(c) if type(c) in (int, float, bool) else c, 90)
                                for c in row) for row in raw)
    default = "yellow" if kind == "highlight" else ("red" if capture_id else "ink")
    return Object(key, kind, rect, colour(args.get("color", default)),
                  number(args.get("width", 3), 1, 24),
                  number(args.get("opacity", .36 if kind == "highlight" else 1), .1, 1),
                  rotation, label, points, cells, ends, capture_id=capture_id, areas=areas,
                  focus=tool == "annotate" and args.get("focus") is True, line_direction=direction,
                  note=tool == "annotate" and kind == "text",
                  handwritten=kind == "text" and (overlay or args.get("style") == "handwritten"))


def line_direction(value):
    x, y, right, bottom = vector(value, 4)
    return (1 if x <= right else -1, 1 if y <= bottom else -1)


def screen_box(args):
    return normalized_box(args["bbox"], args.get("coordinate_space", "normalized_1000"))


def screen_rect(frame, args, linear):
    if "target" in args:
        left, top, right, bottom = frame.ground(args["target"])
        return left, top, right-left, bottom-top
    raw = screen_box(args)
    if not linear:
        x, y, right, bottom = box_map(raw, frame.region)
        return x, y, right-x, bottom-y
    a, b, c, d = raw
    if (a, b) == (c, d):
        raise ValueError("Expected a nonempty line")
    x, y, w, h = frame.region
    return x+min(a, c)*w/1000, y+min(b, d)*h/1000, abs(a-c)*w/1000, abs(b-d)*h/1000


def board_rect(value, linear=False, page=0):
    if linear:
        x, y, right, bottom = vector(value, 4)
        if (x, y) == (right, bottom):
            raise ValueError("Expected a nonempty line")
        width, height = BOARD_SIZE
        return (min(x, right)*width/1000, min(y, bottom)*height/1000+page*height,
                abs(right-x)*width/1000, abs(bottom-y)*height/1000)
    x, y, right, bottom = box_map(value, (0, 0, *BOARD_SIZE))
    return x, y+page*BOARD_SIZE[1], right-x, bottom-y
