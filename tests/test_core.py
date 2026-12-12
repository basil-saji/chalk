from dataclasses import replace
from io import BytesIO
import json
from threading import Event
import unittest

from PIL import Image, ImageDraw

from chalk.capture import Screenshot, changed, signature
from chalk.diagrams import compile_diagram
from chalk.model import Action, Frame, Object, Scene, Segment, board_rect, box_map, endpoints, parse_plan, prepare, wire_polyline
from chalk.speech import Playback
from chalk.teacher import Cancelled, Mock, Savant, PlanStream, SubQNetworkError
from chalk.timeline import DEFER_DRAWING, Timeline
from chalk.visual_plan import VisualPlan


def action(tool, **args):
    return Action(tool, "whiteboard", args, 600)


def fixture():
    image = Image.new("RGB", (960, 540), "white")
    frame = Frame("capture1", "screen", (640, 360), (-1920, 0, 960, 540),
                  (0, 0, 640, 360),
                  ({"id": "l1", "text": "The capacitor stores electrical energy.",
                    "bbox": (100, 200, 600, 270)},))
    output = BytesIO()
    image.save(output, format="PNG")
    return Screenshot(frame, image.size, output.getvalue(), "available", signature(image))


class Coordinates(unittest.TestCase):
    def test_ocr_from_hidpi_monitor_with_negative_origin(self):
        frame = fixture().frame
        self.assertEqual(frame.ground({"type": "ocr", "ids": ["l1"]}),
                         (64, 72, 384, 97.2))
        self.assertEqual(box_map([0, 0, 1000, 1000], frame.pixels), (-1920, 0, -960, 540))

    def test_crop_maps_to_original_logical_overlay(self):
        frame = replace(fixture().frame, region=(240, 80, 120, 60))
        self.assertEqual(frame.ground({"type": "visual_region", "confidence": "high",
                                      "coordinate_space": "normalized_1000",
                                      "bbox": [100, 200, 800, 700]}), (252, 92, 336, 122))

    def test_paragraph_highlight_keeps_line_rectangles(self):
        frame = replace(fixture().frame, ocr=(
            {"id": "l1", "bbox": (100, 200, 600, 270)},
            {"id": "l2", "bbox": (100, 290, 400, 330)},
            {"id": "r1", "bbox": (100, 200, 600, 330), "lines": ["l1", "l2"]},
        ))
        highlight = Action("annotate", "overlay", {"id": "highlight", "capture_id": frame.id,
            "kind": "highlight", "target": {"type": "ocr", "ids": ["r1"]}}, 400)
        mark = prepare(highlight, {}, {frame.id: frame})
        self.assertEqual(mark.areas, ((64, 72, 384, 97.2), (64, 104.4, 256, 118.8)))

    def test_rejects_unknown_ids_and_handles_large_visual_regions(self):
        frame = fixture().frame
        with self.assertRaisesRegex(ValueError, "Unknown OCR reference"):
            frame.ground({"type": "ocr", "ids": ["fake"]})
        self.assertEqual(frame.ground({"type": "visual_region", "confidence": "low",
                         "coordinate_space": "normalized_1000", "bbox": [0, 0, 900, 1000]}),
                         (0, 0, 576, 360))
        for values in ([0, 0, 1001, 1000], [100, 100, 100, 200], [0, 0, float("nan"), 9]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                board_rect(values)

    def test_stable_and_changed_samples(self):
        original = Image.new("RGB", (112, 72), "white")
        current = original.copy()
        self.assertFalse(changed(original, current))
        ImageDraw.Draw(current).rectangle((1, 2, 8, 8), fill="black")
        self.assertFalse(changed(original, current))
        self.assertTrue(changed(original, current, (0, 0, 95, 135)))
        ImageDraw.Draw(current).rectangle((30, 20, 90, 50), fill="black")
        self.assertTrue(changed(original, current))

    def test_signed_monitor_and_google_coordinates_use_one_conversion(self):
        frame = replace(fixture().frame, region=(80, 40, 200, 100))
        target = {"type": "visual_region", "coordinate_space": "gemini_1000",
                  "bbox": [200, 100, 500, 600]}
        self.assertEqual(frame.ground(target), (100, 60, 200, 90))

    def test_unique_quote_can_span_two_ocr_lines(self):
        frame = replace(fixture().frame, ocr=(
            {"id": "l1", "text": "A blue sky", "bbox": (20, 20, 430, 60)},
            {"id": "l2", "text": "is visible", "bbox": (20, 90, 380, 130)},
            {"id": "w1_1", "text": "A", "bbox": (20, 20, 40, 60)},
            {"id": "w1_2", "text": "blue", "bbox": (50, 20, 185, 60)},
            {"id": "w1_3", "text": "sky", "bbox": (200, 20, 430, 60)},
            {"id": "w2_1", "text": "is", "bbox": (20, 90, 55, 130)},
            {"id": "w2_2", "text": "visible", "bbox": (70, 90, 380, 130)},
            {"id": "r1", "text": "A blue sky\nis visible", "bbox": (20, 20, 430, 130),
             "lines": ["l1", "l2"]},
        ))
        boxes = frame.text_boxes({"quote": "BLUE sky is"})
        self.assertEqual(boxes, tuple(box_map(box, frame.region)
                                     for box in [(50, 20, 430, 60), (20, 90, 55, 130)]))
        self.assertRaisesRegex(ValueError, "absent or ambiguous", frame.text_boxes, {"quote": "purple"})

    def test_target_change_ignores_a_caret_and_motion_outside_the_mark(self):
        old = Image.new("RGB", (224, 144), "white")
        target = (300, 300, 750, 480)
        new = old.copy()
        draw = ImageDraw.Draw(new)
        draw.line((70, 45, 70, 52), fill="black")
        draw.rectangle((4, 6, 50, 38), fill="black")
        self.assertFalse(changed(old, new, target))
        draw.rectangle((95, 45, 144, 57), fill="black")
        self.assertTrue(changed(old, new, target))


class Drawing(unittest.TestCase):
    def test_semantic_circuit_compiles_atomically_to_named_editable_objects(self):
        frame = fixture().frame
        frames = {frame.id: frame}
        scene = VisualPlan({})
        circuit = Action("draw_circuit", "overlay", {"id": "rc", "bbox": [60, 90, 820, 780],
            "nodes": [{"id": "R", "kind": "resistor"}, {"id": "C", "kind": "capacitor"}],
            "edges": [{"from_id": "R", "from_pin": "b", "to_id": "C", "to_pin": "a"}]}, 500, "these")
        segment = scene.stage(Segment("See these components.", (circuit,)), frames)
        self.assertEqual([a.args["id"] for a in segment.actions], ["rc-R", "rc-C", "rc-edge0"])
        self.assertTrue(all(a.anchor == "these" and a.args["capture_id"] == frame.id for a in segment.actions))
        wire = scene.scenes[True]["rc-edge0"]
        self.assertEqual(wire.ends, ("rc-R", "b", "rc-C", "a"))
        broken = replace(circuit, args={**circuit.args, "id": "bad", "edges": [
            {"from_id": "R", "from_pin": "fake", "to_id": "C", "to_pin": "a"}]})
        self.assertEqual(scene.stage(Segment("Invalid.", (broken,)), frames).actions, ())
        self.assertNotIn("bad-R", scene.scenes[True])
        graph = Action("draw_function_graph", "whiteboard", {"id": "graph", "bbox": [30, 40, 800, 820],
                       "function": "polynomial", "coefficients": [0, 0, 1]}, 500)
        self.assertEqual([a.tool for a in compile_diagram(graph, {})], ["draw_shape", "draw_shape", "plot_graph"])

    def test_keeps_all_connections_in_a_dense_teaching_step(self):
        actions = [{"tool": "connect", "surface": "whiteboard", "anchor": "Connect",
                    "args": {"id": f"lead{i}", "from_id": "first", "from_pin": "out",
                             "to_id": "last", "to_pin": "a"}, "duration_ms": 600}
                   for i in range(9)]
        plan, rejected = parse_plan({"segments": [{"speech": "Connect the terminals.", "actions": actions}]})
        self.assertEqual(len(plan[0].actions), 9)
        self.assertEqual(rejected, 0)

    def test_a_reversed_arrow_preserves_its_start_and_end(self):
        obj = prepare(action("draw_shape", id="arrow", kind="arrow", bbox=[600, 550, 200, 150]), {}, {})
        self.assertEqual(obj.rect, (200, 97.5, 400, 260))
        self.assertEqual(obj.line_direction, (-1, -1))

    def test_truth_table_accepts_number_cells(self):
        obj = prepare(action("draw_table", id="table", bbox=[40, 100, 450, 600],
                             rows=[["A", "B"], [0, 1], [1, 0]]), {}, {})
        self.assertEqual(obj.cells[1], ("0", "1"))

    def test_feedback_wire_exits_and_enters_on_the_terminal_sides(self):
        first = Object("first", "nor", (200, 120, 120, 55))
        last = Object("last", "nor", (215, 310, 120, 55))
        wire = Object("feedback", "connect", (0, 0, 0, 0), ends=("first", "out", "last", "a"))
        route = wire_polyline(wire, {"first": first, "last": last})
        self.assertGreater(route[1][0], route[0][0])
        self.assertLess(route[-2][0], route[-1][0])
        for (x1, y1), (x2, y2) in zip(route, route[1:]):
            self.assertTrue(x1 == x2 or y1 == y2)
            for gate in (first, last):
                x, y, w, h = gate.rect
                if x1 == x2:
                    self.assertFalse(x < x1 < x+w and min(y1, y2) < y+h and max(y1, y2) > y)
                else:
                    self.assertFalse(y < y1 < y+h and min(x1, x2) < x+w and max(x1, x2) > x)

    def test_code_preserves_indentation_and_can_target_a_later_sheet(self):
        code = "def example():\r\n\tif True:\r\n\t\treturn 1"
        obj = prepare(action("write_code", id="example", text=code,
                             bbox=[40, 100, 900, 180], page=2), {}, {}, board_page=1)
        self.assertEqual(obj.kind, "code")
        self.assertEqual(obj.label, "def example():\n    if True:\n        return 1")
        self.assertGreater(obj.rect[1], 3*650)

    def test_horizontal_and_vertical_board_lines_have_valid_geometry(self):
        horizontal = prepare(action("draw_shape", id="lead", kind="line",
                                    bbox=[120, 350, 400, 350]), {}, {})
        vertical = prepare(action("draw_shape", id="rail", kind="arrow",
                                  bbox=[400, 250, 400, 430]), {}, {})
        self.assertEqual(horizontal.rect[3], 0)
        self.assertEqual(vertical.rect[2], 0)
        with self.assertRaises(ValueError):
            prepare(action("draw_shape", id="dot", kind="line", bbox=[400, 400, 400, 400]), {}, {})

    def test_rejects_invalid_draws_and_protects_student_ink(self):
        scene = {"student": Object("student", "student_path", (0, 0, 10, 10), owner="student")}
        tests = [
            action("erase", id="student"),
            action("draw_shape", id="bad", kind="html", bbox=[0, 0, 100, 100]),
            action("draw_component", id="bad", kind="resistor", bbox=[0, 0, 100, 100], color="script"),
            action("draw_table", id="bad", bbox=[0, 0, 100, 100], rows=[["a", "b"], ["c"]]),
            action("plot_graph", id="bad", bbox=[0, 0, 100, 100], points=[[100, 1], [50, 40]]),
        ]
        for item in tests:
            with self.subTest(item=item), self.assertRaises(ValueError):
                prepare(item, scene, {})

    def test_connections_follow_edited_components_and_undo_restores_them(self):
        scene = Scene()
        resistor = prepare(action("draw_component", id="r1", kind="resistor",
                                  bbox=[100, 100, 300, 300]), {}, {})
        capacitor = prepare(action("draw_component", id="c1", kind="capacitor",
                                   bbox=[600, 100, 800, 300]), {}, {})
        scene.put(resistor)
        scene.put(capacitor)
        wire = prepare(action("connect", id="w1", from_id="r1", from_pin="b",
                              to_id="c1", to_pin="a"), scene.objects, {})
        scene.put(wire)
        self.assertEqual(endpoints(wire, scene.objects), ((300, 130), (600, 130)))
        scene.put(replace(resistor, rotation=90))
        self.assertEqual(endpoints(wire, scene.objects)[0], (200, 230))
        scene.remove("r1")
        self.assertNotIn("w1", scene.objects)
        scene.undo()
        self.assertIn("w1", scene.objects)
        scene.redo()
        self.assertNotIn("w1", scene.objects)
        with self.assertRaises(ValueError):
            prepare(action("connect", id="w2", from_id="c1", from_pin="bad",
                           to_id="c1", to_pin="a"), scene.objects, {})

    def test_invalid_plan_action_does_not_prevent_narration(self):
        segments, rejected = parse_plan({"segments": [{"speech": "This is a pen.",
            "actions": [{"tool": "draw_path", "surface": "whiteboard", "anchor": "pencil",
                         "args": {}, "duration_ms": 30}]}]})
        self.assertEqual(segments, (Segment("This is a pen.", ()),))
        self.assertEqual(rejected, 1)


class Teaching(unittest.TestCase):
    def test_requested_drawing_gets_one_repair_and_refuses_false_success(self):
        requests = []
        reply = {"choices": [{"finish_reason": "stop", "message": {
            "content": '{"segments":[{"speech":"An answer.","actions":[]}]}'}}]}

        def transport(payload):
            requests.append(payload["max_tokens"])
            return reply

        with self.assertRaisesRegex(ValueError, "requested visual"):
            Savant("fixture", transport).teach({"question": "Draw an ellipse."}, fixture(), None, Event())
        self.assertEqual(len(requests), 2)
        self.assertLess(requests[-1], requests[0])

    def test_recovers_bad_action_and_preserves_good_narration(self):
        requests = []
        original = fixture()

        def transport(payload):
            requests.append(payload["max_tokens"])
            name = "unknown" if len(requests) == 1 else "Ellipse"
            return {"choices": [{"message": {"content": json.dumps({"segments": [{
                "speech": "This is the relevant area." if len(requests) == 1 else "Here it is.",
                "actions": [{"tool": "draw_shape", "surface": "overlay", "anchor": "Here",
                             "args": {"id": "mark", "kind": name, "bbox": [100, 200, 300, 700]},
                             "duration_ms": 100}],
            }]})}}]}

        result, _, rejected = Savant("fixture", transport).teach(
            {"question": "Circle this."}, original, None, Event())
        self.assertEqual(len(requests), 2)
        self.assertEqual(rejected, 1)
        self.assertFalse(result[0].actions)
        repaired = result[1].actions[0]
        self.assertEqual((repaired.anchor, repaired.args["kind"], repaired.args["capture_id"]),
                         ("Here", "ellipse", original.frame.id))

    def test_model_can_choose_speech_without_a_surface_override(self):
        requests = []

        def transport(payload):
            requests.append(payload)
            return {"choices": [{"finish_reason": "stop", "message": {"content":
                '{"segments":[{"speech":"Here is the answer.","actions":[]}]}'}}]}

        plan, _, _ = Savant("fixture", transport).teach(
            {"question": "Explain what this sentence means."}, fixture(), None, Event())
        self.assertEqual(len(requests), 1)
        self.assertNotIn("preferred_visual_surface", requests[0]["messages"][1]["content"][0]["text"])
        self.assertEqual(plan[0].actions, ())

    def test_plan_stream_emits_a_complete_step_before_the_rest_of_the_plan(self):
        steps = []
        stream = PlanStream(steps.append)
        stream(' { "segments" : [{"speech":"First')
        self.assertEqual(steps, [])
        stream(' step.", "actions":[]}, {"speech":"Second')
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["speech"], "First step.")
        stream(' step.", "actions":[]}] }')
        self.assertEqual(len(steps), 2)

    def test_subq_retries_a_network_timeout_before_the_first_step(self):
        requests = []

        def transport(payload):
            requests.append(payload)
            if len(requests) == 1:
                raise SubQNetworkError("timed out", retryable=True)
            return {"choices": [{"finish_reason": "stop", "message": {"content":
                '{"segments":[{"speech":"Here is the answer.","actions":[]}]}'}}]}

        plan, _, _ = Savant("fixture", transport).teach(
            {"question": "Explain this"}, fixture(), None, Event())
        self.assertEqual(len(requests), 2)
        self.assertNotIn("tools", requests[1])
        self.assertEqual(plan[0].speech, "Here is the answer.")

    def test_subq_retries_truncated_nor_plan_with_more_output_tokens(self):
        requests = []
        final = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
            "segments": [{"speech": "A NOR gate outputs one only when both inputs are zero.",
                          "actions": [{"tool": "draw_component", "surface": "whiteboard",
                                       "anchor": "A NOR gate", "duration_ms": 600,
                                       "args_json": '{"id":"norExample","bbox":[100,220,380,510],"kind":"nor"}'}]}],
        })}}]}

        def transport(payload):
            requests.append(json.loads(json.dumps(payload)))
            if len(requests) == 1:
                return {"choices": [{"finish_reason": "length", "message": {
                    "tool_calls": [{"id": "truncated", "function": {"name": "inspect_region",
                                                                  "arguments": "{"}}],
                }}]}
            return final

        original = fixture()
        plan, _, _ = Savant("fixture", transport).teach(
            {"question": "give the nor versioin of this"}, original,
            lambda _: self.fail("A truncated tool call must never run"), Event())
        self.assertEqual(len(requests), 2)
        self.assertGreater(requests[0]["max_tokens"], 16_000)
        self.assertGreater(requests[1]["max_tokens"], requests[0]["max_tokens"])
        self.assertEqual(requests[0]["messages"], requests[1]["messages"])
        self.assertIn("NOR gate", plan[0].speech)

    def test_subq_stops_after_one_output_limit_retry(self):
        requests = []

        def transport(payload):
            requests.append(payload["max_tokens"])
            return {"choices": [{"finish_reason": "length", "message": {"content": None}}]}

        with self.assertRaisesRegex(ValueError, "output token limit"):
            Savant("fixture", transport).teach({"question": "NOR version?"}, fixture(), None, Event())
        self.assertEqual(len(requests), 2)

    def test_subq_filter_is_reported_without_retry(self):
        requests = []

        def transport(payload):
            requests.append(payload)
            return {"choices": [{"finish_reason": "content_filter", "message": {"content": None}}]}

        with self.assertRaisesRegex(ValueError, "content filter"):
            Savant("fixture", transport).teach({"question": "NOR version?"}, fixture(), None, Event())
        self.assertEqual(len(requests), 1)

    def test_mock_marks_the_selection_independent_of_the_question(self):
        original = fixture()
        plan, frames, rejected = Mock().teach(
            {"question": "Any words", "selection": [100, 200, 600, 270]}, original, None, Event())
        obj = prepare(plan[0].actions[0], {}, frames)
        self.assertEqual((obj.kind, obj.capture_id, rejected), ("circle", original.frame.id, 0))
        self.assertAlmostEqual(obj.rect[0], 64)

    def test_subq_vision_and_tool_roundtrip(self):
        requests = []

        def transport(payload):
            requests.append(json.loads(json.dumps(payload)))
            if len(requests) == 1:
                return {"choices": [{"message": {"tool_calls": [
                    {"id": "inspect1", "type": "function", "function": {"name": "inspect_region",
                     "arguments": '{"bbox":[150,200,700,700]}' }},
                    {"id": "inspect2", "type": "function", "function": {"name": "inspect_canvas",
                     "arguments": "{}"}},
                ]}}]}
            args = {"id": "mark", "capture_id": "crop1", "kind": "underline",
                    "target": {"type": "ocr", "ids": ["l1"]}}
            return {"choices": [{"message": {"content": json.dumps({"segments": [{
                "speech": "Here is the line.",
                "actions": [{"tool": "annotate", "surface": "overlay", "anchor": "Here",
                             "duration_ms": 600, "args_json": json.dumps(args)}],
            }]})}}]}

        original = fixture()
        crop = replace(original, frame=replace(original.frame, id="crop1", region=(96, 72, 352, 180)))
        plan, frames, rejected = Savant("test", transport).teach(
            {"question": "Underline this", "whiteboard": []}, original, lambda box: crop, Event())
        obj = prepare(plan[0].actions[0], {}, frames)
        self.assertEqual((obj.capture_id, obj.kind, rejected), ("crop1", "underline", 0))
        self.assertEqual(requests[0]["model"], "subq-savant-1.4")
        self.assertEqual(requests[0]["response_format"]["type"], "json_schema")
        self.assertEqual(requests[0]["messages"][1]["content"][-1]["type"], "image_url")
        self.assertTrue(requests[0]["messages"][1]["content"][-1]["image_url"]["url"].startswith(
            "data:image/jpeg;base64,"))
        self.assertEqual(requests[1]["messages"][-3]["tool_call_id"], "inspect1")
        self.assertEqual(requests[1]["messages"][-1]["content"][-1]["type"], "image_url")

    def test_subq_discards_cancelled_network_result(self):
        cancel = Event()

        def transport(payload):
            cancel.set()
            return {}

        with self.assertRaises(Cancelled):
            Savant("test", transport).teach({}, fixture(), None, cancel)


class Scheduling(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.events = []
        self.jobs = []
        self.timeline = Timeline(self.play, lambda a: a.args["id"],
            lambda h, p: self.events.append(("progress", h, p)),
            lambda h, done: self.events.append(("finish", h, done)),
            lambda text, error: self.events.append(("caption", text)),
            lambda text, done: self.events.append(("record", text, done)),
            lambda: self.events.append(("idle",)), clock=lambda: self.now)

    def test_anchor_uses_spoken_position_and_stop_clears_delayed_actions(self):
        first = Action("draw_shape", "overlay", {"id": "first"}, 100, "See")
        later = Action("draw_shape", "overlay", {"id": "later"}, 100, "blue gate", 250)
        self.timeline.start([Segment("See the blue, gate now.", (first, later))])
        self.timeline.tick()
        job = self.jobs[0]
        job.started.set()
        job.position = 0
        self.timeline.tick()
        self.now = .12
        self.timeline.tick()
        self.assertIn(("finish", "first", True), self.events)
        job.position = len("See the ")
        self.now = .18
        self.timeline.tick()
        self.assertEqual(len(self.timeline.delayed), 1)
        self.timeline.stop()
        self.now = .6
        self.timeline.tick()
        self.assertTrue(job.cancelled.is_set())
        self.assertFalse(self.timeline.delayed)
        self.assertFalse(any(len(event) > 1 and event[1] == "later" for event in self.events))

    def test_stream_waits_for_later_steps_without_replaying_the_first(self):
        self.timeline.start((), streaming=True)
        self.timeline.append(Segment("First", ()))
        self.timeline.tick()
        self.jobs[0].started.set()
        self.jobs[0].finished.set()
        self.timeline.tick()
        self.timeline.tick()
        self.assertTrue(self.timeline.active)
        self.assertEqual(len(self.jobs), 1)
        self.timeline.append(Segment("Second", ()))
        self.timeline.streaming = False
        self.timeline.tick()
        self.jobs[1].finished.set()
        self.timeline.tick()
        self.timeline.tick()
        self.assertEqual([e for e in self.events if e[0] == "play"],
                         [("play", "First"), ("play", "Second")])
        self.assertFalse(self.timeline.active)

    def play(self, text):
        job = Playback()
        self.jobs.append(job)
        self.events.append(("play", text))
        return job

    def test_starts_drawing_with_audio_and_waits_to_advance(self):
        self.timeline.start([Segment("First", (action("write", id="a"),)), Segment("Second", ())])
        self.timeline.tick()
        self.assertEqual(self.events, [("play", "First"), ("caption", "First")])
        self.jobs[0].started.set()
        self.timeline.tick()
        self.now = .3
        self.timeline.tick()
        self.assertIn(("progress", "a", .5), self.events)
        self.now = .7
        self.timeline.tick()
        self.assertIn(("finish", "a", True), self.events)
        self.assertEqual(len(self.jobs), 1)
        self.jobs[0].finished.set()
        self.timeline.tick()
        self.timeline.tick()
        self.assertEqual(len(self.jobs), 2)

    def test_streamed_connection_retries_when_a_later_step_introduces_the_endpoints(self):
        available = set()

        def begin(a):
            if a.tool == "connect":
                return a.args["id"] if "gate" in available else DEFER_DRAWING
            available.add(a.args["id"])
            return a.args["id"]

        self.timeline.begin = begin
        self.timeline.start([Segment("A connection.", (action("connect", id="lead"),)),
                             Segment("A gate.", (action("draw_component", id="gate"),))])
        self.timeline.tick()
        self.jobs[0].finished.set()
        self.timeline.tick()
        self.timeline.tick()
        self.jobs[1].finished.set()
        self.timeline.tick()
        self.now = .7
        self.timeline.tick()
        self.assertIn(("finish", "lead", True), self.events)

    def test_stop_retains_completed_draws_and_drops_pending_segments(self):
        self.timeline.start([Segment("First", (replace(action("write", id="a"), duration=100),
                                              action("write", id="b"))), Segment("Second", ())])
        self.timeline.tick()
        self.jobs[0].started.set()
        self.jobs[0].spoken = "First"
        self.timeline.tick()
        self.now = .2
        self.timeline.tick()
        self.timeline.stop()
        self.now = 20.
        self.timeline.tick()
        self.assertTrue(self.jobs[0].cancelled.is_set())
        self.assertIn(("finish", "a", True), self.events)
        self.assertIn(("finish", "b", False), self.events)
        self.assertIn(("record", "First", False), self.events)
        self.assertEqual(len(self.jobs), 1)


if __name__ == "__main__":
    unittest.main()
