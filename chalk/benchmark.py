"""Repeatable visual-teaching fixtures using only synthetic study material."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from threading import Event
from time import monotonic

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtGui import QColor, QImage, QPainter

from .capture import analyze
from .drawing import render
from .model import Object, prepare
from .teacher import make_provider
from .windows import read_key


def fixtures():
    source = Image.new("RGB", (1000, 650), "#ffffff")
    draw = ImageDraw.Draw(source)
    heading = ImageFont.truetype("arial.ttf", 30)
    text = ImageFont.truetype("arial.ttf", 23)
    mono = ImageFont.truetype("consola.ttf", 24)
    draw.text((90, 45), "Study sheet: introductory electronics", font=heading, fill="#121212")
    target = "The capacitor stores electrical energy."
    sentence = draw.textbbox((90, 130), target, font=text)
    draw.text((90, 130), target, font=text, fill="#121212")
    draw.text((90, 175), "A resistor limits current.", font=text, fill="#121212")
    keyword = draw.textbbox((90, 175), "A resistor", font=text)
    keyword = (keyword[0]+20, *keyword[1:])
    draw.line([(485, 330), (630, 330)], fill="black", width=5)
    draw.line([(630, 301), (630, 359)], fill="black", width=5)
    draw.line([(652, 301), (652, 359)], fill="black", width=5)
    draw.line([(652, 330), (850, 330)], fill="black", width=5)
    draw.text((628, 370), "C1", font=text, fill="#121212")
    draw.text((90, 465), "def average(values):", font=mono, fill="#121212")
    bug = "    return sum(values) / 0"
    bug_box = draw.textbbox((90, 503), bug, font=mono)
    draw.text((90, 503), bug, font=mono, fill="#121212")
    image = analyze(source, "synthetic", source.size, (0, 0, *source.size))
    return image, (
        ("pdf-sentence", f"Highlight the sentence “{target}” on screen.", sentence, (), 0),
        ("capacitor", "Circle the capacitor plates shown in the screenshot.", (627, 298, 655, 362), (), 0),
        ("keyword", "Underline just the word resistor on the study sheet.", keyword, (), 0),
        ("code-error", "Identify why average fails and highlight its faulty line on screen.", bug_box, (), 0),
        ("rc-circuit", "Draw a series RC circuit with a voltage source and a closed return path.",
         None, ("resistor", "capacitor", "voltage_source"), 3),
        ("jk-flip-flop", "Draw a labeled JK flip-flop with its inputs and outputs.",
         None, ("jk_flip_flop",), 0),
        ("ripple-counter", "Draw a 3-bit ripple counter using three JK flip-flops and connect the clock chain.",
         None, ("jk_flip_flop",)*3, 2),
        ("timing", "Draw a timing diagram showing a clock and a divide-by-two output.",
         None, ("draw_waveform",)*2, 0),
        ("fsm", "Draw a two-state toggle FSM with states On and Off and transitions in both directions.",
         None, ("fsm_state",)*2, 2),
        ("follow-up", "Keep the existing resistor R1 and add a capacitor connected to its right terminal.",
         None, ("capacitor",), 1),
    )


def intersection_over_union(actual, expected):
    x, y, w, h = actual
    left, top, right, bottom = expected
    overlap = max(0, min(x+w, right)-max(x, left))*max(0, min(y+h, bottom)-max(y, top))
    return round(overlap/(w*h+(right-left)*(bottom-top)-overlap), 3)


def check_case(provider, key, model, image, case):
    name, question, target, kinds, wires = case
    engine = make_provider(provider, key, model)
    seed = Object("r1", "resistor", (75, 100, 130, 70), label="R1")
    objects = {True: {}, False: {"r1": seed} if name == "follow-up" else {}}
    elapsed = lambda: round((monotonic()-start)*1000)
    stats = {"case": name, "first_segment_ms": None, "first_rendered_visual_ms": None,
             "rendered_actions": 0, "emitted_actions": 0, "rejected_actions": None,
             "target_iou": None, "diagram_structure": None}

    def step(segment, frames):
        if stats["first_segment_ms"] is None:
            stats["first_segment_ms"] = elapsed()
        for action in segment.actions:
            overlay = action.surface == "overlay"
            scene = objects[overlay]
            if action.tool == "set_surface":
                continue
            stats["emitted_actions"] += 1
            try:
                obj = prepare(action, scene, frames)
                if action.tool == "erase":
                    scene.pop(obj.id)
                    stats["rendered_actions"] += 1
                    continue
                raster = QImage(1000, 650, QImage.Format.Format_ARGB32_Premultiplied)
                raster.fill(QColor("#ffffff"))
                before = raster.copy()
                painter = QPainter(raster)
                try:
                    if not overlay:
                        painter.translate(0, -int(obj.rect[1]//650)*650)
                    render(painter, obj, scene, 1)
                finally:
                    painter.end()
                if raster == before:
                    continue
                scene[obj.id] = obj
                stats["rendered_actions"] += 1
                if stats["first_rendered_visual_ms"] is None:
                    stats["first_rendered_visual_ms"] = elapsed()
                if target and overlay and not obj.ends:
                    stats["target_iou"] = max(stats["target_iou"] or 0, intersection_over_union(obj.rect, target))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue

    start = monotonic()
    try:
        _, _, stats["rejected_actions"] = engine.teach(
            {"question": question, "whiteboard": [asdict(obj) for obj in objects[False].values()],
             "screen_marks_available": True}, image, None, Event(), step)
        stats["status"] = "completed"
    except ValueError as exc:
        stats["status"] = (f"http_{exc.status}" if hasattr(exc, "status") else
                           "requested_visual_unavailable" if "requested visual" in str(exc) else type(exc).__name__)
    stats.update(total_ms=elapsed(), model=engine.model, api_usage=getattr(engine, "last_usage", []))
    candidates = list(objects[False].values()) + list(objects[True].values())
    if kinds:
        actual = [obj.kind for obj in candidates]
        connections = [obj for obj in candidates if obj.ends]
        stats["diagram_structure"] = (all(actual.count(kind) >= kinds.count(kind) for kind in set(kinds))
                                      and len(connections) >= wires)
        if name == "follow-up":
            stats["diagram_structure"] &= objects[False].get(seed.id) == seed and any(
                "r1" in obj.ends[::2] for obj in connections)
    return stats


def run(provider, model, output):
    image, cases = fixtures()
    selected = (provider,) if provider in ("subq", "gemini") else ("subq", "gemini")
    report = {"fixture": "study-sheet-v1", "rendering": "QPainter image, excluding audio and native window latency",
              "usage_scope": "completed provider responses; cancelled hedges unavailable", "providers": {}}

    def teaching_cases(name):
        key = read_key(name)
        if not key:
            return {"status": "credential_unavailable"}
        runs = []
        for case in cases:
            item = check_case(name, key, model or "gemini-3.5-flash-lite", image, case)
            print(name, item["case"], item["status"], item["first_rendered_visual_ms"], flush=True)
            runs.append(item)
        return {"status": "completed", "cases": runs}

    with ThreadPoolExecutor(max_workers=len(selected)) as workers:
        report["providers"] = dict(zip(selected, workers.map(teaching_cases, selected)))
    raw = json.dumps(report, indent=2)
    if output:
        output.write_text(raw+"\n", encoding="utf-8")
    else:
        print(raw)
    return 0
