from dataclasses import replace
import json
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from chalk import capture
from chalk.diagrams import compile_diagram
from chalk.execution import ExecutionOutcome, VisualExecution
from chalk.model import Action, Object, Segment
from chalk.speech import Playback
from chalk.teacher import Gemini, PlanStream, RequestCancellation, TurnBudget
from chalk.teaching_context import compact_ocr, relevant_entries
from chalk.timeline import Timeline
from chalk.visual_plan import VisualPlan


def action(tool, key, **args):
    return Action(tool, "whiteboard", {"id": key, **args}, 100)


class Streaming(TestCase):
    def test_emits_first_step_before_root_end_with_earlier_nested_fields(self):
        items = []
        stream = PlanStream(items.append)
        body = '{"metadata":{"segments":"fake","array":[12,44]},"selected":true,' \
               '"segments":[{"speech":"First.","actions":[]},'
        for char in body:
            stream(char)
        self.assertEqual(items, [{"speech": "First.", "actions": []}])
        stream('{"actions":[],"speech":"Next."}],"other":true}')
        self.assertEqual([item["speech"] for item in items], ["First.", "Next."])

    def test_abort_callback_closes_active_request_only(self):
        token = RequestCancellation(Event())
        aborted = []
        token.set_abort(lambda: aborted.append("socket"))
        token.cancel()
        self.assertEqual(aborted, ["socket"])
        self.assertTrue(token.is_set())
        quota = TurnBudget(requests=1)
        quota.take()
        self.assertRaisesRegex(ValueError, "request limit", quota.take)


class ContextPreparation(TestCase):
    def test_missing_exact_quote_mark_is_repaired_without_an_api_retry(self):
        with patch("chalk.capture._run_ocr", return_value=()):
            original = capture.analyze(Image.new("RGB", (150, 80), "white"),
                                       "quote-test", (150, 80), (0, 0, 150, 80))
        frame = replace(original.frame, ocr=({"id": "l1", "text": "The capacitor stores energy.",
                                              "bbox": [30, 100, 700, 170]},))
        original = replace(original, frame=frame)
        requests = []

        def transport(payload):
            requests.append(payload)
            raw = {"segments": [{"speech": "I will try.", "actions": []}]}
            return {"choices": [{"message": {"content": json.dumps(raw)}}]}

        lesson, _, _ = Gemini("fixture", transport).teach(
            {"question": 'Highlight the sentence “The capacitor stores energy.” on screen.'},
            original, None, Event())
        self.assertEqual(len(requests), 1)
        self.assertEqual(lesson[0].actions[0].args["target"]["type"], "ocr")

    def test_reuses_exact_ocr_and_encoded_raster_without_reusing_changed_geometry(self):
        raster = Image.new("RGB", (375, 240), "white")
        other = raster.copy()
        other.putpixel((7, 8), (0, 0, 0))
        metrics = ("latency-test", (250, 160), (-375, 0, 375, 240))
        with patch("chalk.capture._run_ocr", return_value=()) as windows_ocr:
            first = capture.analyze(raster, *metrics)
            self.assertIs(first, capture.analyze(raster.copy(), *metrics))
            changed = capture.analyze(other, *metrics)
            moved = capture.analyze(raster, metrics[0], metrics[1], (0, 0, 375, 240))
            self.assertNotEqual(first.frame.id, changed.frame.id)
            self.assertNotEqual(first.frame.id, moved.frame.id)
            self.assertEqual(windows_ocr.call_count, 3)
        self.assertIsNone(first.png)
        self.assertEqual(first.aspect_media[0], (375, 240))
        self.assertTrue(first.aspect_media[1].startswith("data:image/jpeg;"))
        self.assertIs(first.aspect_media, first.aspect_media)

    def test_compaction_keeps_relevant_words_and_wire_dependencies(self):
        entries = [{"id": f"l{i}", "text": "ordinary content", "bbox": [0, 0, 20, 20]} for i in range(1, 61)]
        entries[-1]["text"] = "voltage"
        entries.append({"id": "w60_1", "text": "voltage", "bbox": [0, 0, 20, 20]})
        self.assertIn("w60_1", {entry["id"] for entry in compact_ocr(entries, {"question": "Underline voltage"})})
        scene = [{"id": f"item{i}", "kind": "ellipse"} for i in range(20)]
        scene += [{"id": "wire", "kind": "connect", "ends": ("item0", "a", "item1", "b")}]
        packed = {entry["id"] for entry in relevant_entries(scene, "wire")}
        self.assertTrue({"wire", "item0", "item1"} <= packed)


class Recovery(TestCase):
    def test_streamed_connection_waits_for_the_next_segment(self):
        plan = VisualPlan({})
        wire = action("connect", "wire", from_id="r", from_pin="b", to_id="c", to_pin="a")
        self.assertEqual(plan.stage(Segment("The wire.", (wire,)), {}).actions, ())
        first = action("draw_component", "r", kind="resistor", bbox=[10, 20, 200, 200])
        last = action("draw_component", "c", kind="capacitor", bbox=[400, 20, 600, 200])
        self.assertEqual([item.tool for item in plan.stage(Segment("Components.", (first, last)), {}).actions],
                         ["draw_component", "draw_component", "connect"])
        self.assertEqual(plan.finalize(), 0)

    def test_missing_committed_component_is_partial_even_when_another_component_survives(self):
        tracker = VisualExecution()
        first, last = action("draw_component", "r"), action("draw_component", "c")
        a, b = Object("r", "resistor", (1, 2, 3, 4)), Object("c", "capacitor", (8, 2, 3, 4))
        board = SimpleNamespace(overlay=False, scene=SimpleNamespace(objects={"r": a, "c": b}))
        tracker.expect(Segment("Components.", (first, last)))
        tracker.report(first, ExecutionOutcome("committed", evidence=(board, a)))
        tracker.report(last, ExecutionOutcome("committed", evidence=(board, b)))
        del board.scene.objects["c"]
        tracker.verify_scene()
        self.assertEqual(tracker.missing()[0][1].reason, "scene_incomplete")
        self.assertIn("partial", tracker.notice())
        board.scene.objects["c"] = b
        tracker.report(last, ExecutionOutcome("committed", evidence=(board, b)))
        self.assertFalse(tracker.notice())

    def test_runtime_failure_interrupts_narration_and_returns_structured_result(self):
        audio, results, captions = Playback(), [], []
        audio.started.set()
        audio.position = 0
        timeline = Timeline(lambda _: audio, lambda _: None, lambda *_: None, lambda *_: None,
                            lambda text, warning: captions.append(text), lambda *_: None, lambda: None,
                            outcome=lambda item, outcome: results.append(outcome))
        timeline.start([Segment("Look at the resistor.", (action("draw_component", "r"),))])
        timeline.tick()
        self.assertTrue(audio.cancelled.is_set())
        self.assertEqual(results[0].status, "failed")
        self.assertIn("couldn’t", captions[-1])

    def test_closed_circuit_requires_return_and_division_checks_edges(self):
        circuit = action("draw_circuit", "loop", bbox=[0, 0, 800, 700], topology="closed_loop",
                         nodes=[{"id": "r", "kind": "resistor"}, {"id": "v", "kind": "voltage_source"}],
                         edges=[{"from_id": "r", "from_pin": "b", "to_id": "v", "to_pin": "negative"}])
        self.assertRaisesRegex(ValueError, "return path", compile_diagram, circuit, {})
        circuit.args["edges"].append({"from_id": "v", "from_pin": "positive", "to_id": "r", "to_pin": "a"})
        self.assertEqual(len(compile_diagram(circuit, {})), 4)
        timing = action("draw_timing_diagram", "clock", bbox=[0, 0, 800, 700],
                        signals=[{"label": "clk", "states": [0, 1]*4}, {"label": "out", "states": [0, 1]*4}],
                        division={"input": "clk", "output": "out", "ratio": 2})
        self.assertRaisesRegex(ValueError, "declared clock division", compile_diagram, timing, {})
        corrected = replace(timing, args={**timing.args, "signals": [
            timing.args["signals"][0], {"label": "out", "states": [0, 1, 1, 0]*2}]})
        self.assertEqual(len(compile_diagram(corrected, {})), 4)
