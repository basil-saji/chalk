"""Run the native vector scene, timeline and rasteriser without a provider."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from PySide6.QtCore import QSettings

from .capture import signature
from .model import Action, Frame, Segment, SHAPES, TERMINALS
from .speech import Playback
from .timeline import Timeline
from .ui import Tutor
from .visual_plan import VisualPlan
from .windows import foreground


def exercises(surface, capture_id):
    overlay = surface == "overlay"

    def draw(tool, key, **params):
        if overlay:
            params["capture_id"] = capture_id
        return Action(tool, surface, {"id": key, **params}, 120, "middle")

    def tile(index):
        row, column = divmod(index, 8)
        x, y = 22+column*122, 38+row*111
        return [x, y, x+89, y+72]

    for index, kind in enumerate(sorted(SHAPES)):
        points = [[0, 800], [500, 100], [1000, 800]]
        yield draw("draw_shape", f"shape{index}", bbox=tile(index), kind=kind, points=points)
    for index, kind in enumerate(sorted(TERMINALS), 16):
        yield draw("draw_component", f"component{index}", bbox=tile(index), kind=kind)
    # Intentionally group the alteration operations around a private teacher object.
    yield draw("draw_component", "start", bbox=[25, 680, 145, 760], kind="resistor")
    yield draw("draw_component", "end", bbox=[220, 680, 340, 760], kind="capacitor")
    yield draw("connect", "lead", from_id="start", from_pin="b", to_id="end", to_pin="a")
    yield draw("transform", "start", bbox=[25, 645, 145, 725], rotation=8)
    yield draw("animate", "start")
    yield draw("draw_path", "path", bbox=[420, 650, 520, 740], points=[[0, 0], [200, 900], [1000, 220]])
    yield draw("draw_waveform", "wave", bbox=[565, 650, 715, 710], points=[[0, 0], [500, 0], [1000, 1000]])
    yield draw("plot_graph", "plot", bbox=[780, 650, 940, 710], points=[[0, 1000], [500, 750], [1000, 0]])
    yield draw("draw_table", "table", bbox=[20, 815, 170, 940], rows=[["A", "Q"], ["0", "1"]])
    yield draw("write", "text", bbox=[190, 795, 360, 930], text="The label")
    yield draw("write_math", "math", bbox=[370, 815, 525, 885], text="τ = RC")
    if overlay:
        yield draw("write_code", "code", text="x = 1", target={"type": "visual_region",
                   "coordinate_space": "normalized_1000", "bbox": [540, 815, 950, 990]})
        yield draw("annotate", "ocr", kind="underline", target={"type": "ocr", "ids": ["l1"]})
    else:
        yield draw("write_code", "code", text="x = 1", bbox=[544, 815, 960, 980])
    yield draw("erase", "start")
    yield draw("set_surface", "surface")
    with_box = {"bbox": [330, 170, 780, 450]}
    pins = [{"from_id": "input", "from_pin": "b", "to_id": "output", "to_pin": "a"}]
    yield draw("draw_circuit", "circuit", **with_box, nodes=[
        {"id": "input", "kind": "resistor"}, {"id": "output", "kind": "capacitor"}], edges=pins)
    yield draw("draw_logic_circuit", "logic", **with_box, nodes=[
        {"id": "input", "kind": "buffer"}, {"id": "output", "kind": "xor"}],
        edges=[{**pins[0], "from_pin": "out"}])
    for tool in ("draw_flowchart", "draw_state_machine"):
        yield draw(tool, tool, **with_box, nodes=[{"id": "input", "label": "Start"},
                                                {"id": "output", "label": "End"}],
                   edges=[{"from_id": "input", "to_id": "output", "label": "next"}])
    yield draw("draw_timing_diagram", "timing", **with_box,
               signals=[{"label": "CLK", "states": [0, 1, 0, 1]}, {"label": "Q", "states": [0, 0, 1, 1]}])
    yield draw("draw_function_graph", "function", **with_box, function="polynomial", coefficients=[0, 0, 1])


def run(app, output=None):
    from .model import DIAGRAM_TOOLS

    with TemporaryDirectory() as folder:
        settings = QSettings(str(Path(folder)/"chalk.ini"), QSettings.Format.IniFormat)
        tutor = Tutor(app, diagnostic=True, provider="mock", settings=settings)
        tutor.timer.stop()
        tutor.watch_timer.stop()
        tutor.panel.hide()
        tutor.board.present = lambda *args, **kwargs: None
        overlay = tutor.overlays[app.primaryScreen()]
        for layer in tutor.overlays.values():
            layer.hide()
        size = overlay.width(), overlay.height()
        original = signature(Image.new("RGB", size, "white"))
        frame = Frame("probe", "synthetic", size, overlay.pixel_rect(), (0, 0, *size),
                      ({"id": "l1", "bbox": (40, 742, 220, 785), "text": "Synthetic target"},))
        tutor.frames = {frame.id: frame}
        tutor.turn_image = overlay, original, foreground() or tutor.external, tutor.cancel
        tutor.samples[overlay] = original
        result = []
        for surface, canvas in (("overlay", overlay), ("whiteboard", tutor.board.canvas)):
            tutor.board_origin = 0
            visual = VisualPlan({})
            for action in exercises(surface, frame.id):
                if action.tool == "draw_circuit" and output:
                    canvas.grab().save(str(output.with_name(f"{output.stem}-{surface}.png")))
                if action.tool in DIAGRAM_TOOLS:
                    canvas.scene.clear()
                segment = visual.stage(Segment("Start, middle, end.", (action,)), tutor.frames)
                before = canvas.grab().toImage()
                scheduled = []
                now = 0.
                audio = Playback()
                audio.started.set()
                audio.position = 0

                def activate(item):
                    scheduled.append(audio.position)
                    return tutor.begin_action(item)

                timeline = Timeline(lambda _: audio, activate, tutor.update_action, tutor.finish_action,
                                    lambda *_: None, lambda *_: None, lambda: None, clock=lambda: now)
                timeline.start((segment,))
                timeline.tick()
                premature = bool(scheduled)
                audio.position = 7
                now = .3
                timeline.tick()
                audio.finished.set()
                for moment in range(36, 180, 6):
                    now = moment/100
                    timeline.tick()
                edited = action.tool in ("animate", "set_surface")
                changed = before != canvas.grab().toImage()
                visible = changed or edited
                committed = bool(segment.actions) and all(
                    (item.tool == "erase") != (item.args["id"] in canvas.scene.objects)
                    or item.tool == "set_surface" for item in segment.actions)
                anchored = not premature and scheduled == [7]*len(segment.actions)
                result.append({"surface": surface, "tool": action.tool, "kind": action.args.get("kind"),
                               "anchored": anchored, "pixel_change": changed,
                               "passed": anchored and visible and committed})
        tutor.stop()
    report = {"mode": "offline", "speech_clock": "simulated SAPI boundary", "operations": result}
    if output:
        output.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    failures = [item for item in result if not item["passed"]]
    print(f"Visual probe: {len(result)-len(failures)}/{len(result)} anchored operations passed")
    for item in failures:
        print(item)
    return int(bool(failures))
