from io import BytesIO
from dataclasses import replace
import json
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image

from chalk.capture import Screenshot, signature
from chalk.model import Frame, prepare
from chalk.teacher import Gemini, ProviderHTTPError


class GeminiTests(TestCase):
    def test_flash_lite_native_schema_can_request_one_fresh_crop(self):
        frame = Frame("main", "fixture", (100, 80), (0, 0, 100, 80), (0, 0, 100, 80))
        image = Image.new("RGB", (100, 80), "white")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        original = Screenshot(frame, image.size, buffer.getvalue(), "available", signature(image))
        cropped = replace(original, frame=replace(frame, id="detail", region=(20, 16, 70, 48)))
        box = [200, 200, 900, 800]
        plans = [{"segments": [], "inspection_bbox": box}, {"segments": [{
            "speech": "Here is the part.", "actions": [{"tool": "annotate", "surface": "overlay",
                "anchor": "the part", "duration_ms": 500, "args": {"id": "mark", "kind": "circle",
                    "capture_id": "detail", "target": {"type": "visual_region",
                        "coordinate_space": "gemini_1000", "bbox": [100, 200, 500, 700]}}}],
        }]}]

        def native_stream(plan):
            text = json.dumps(plan)
            chunks = [{"candidates": [{"content": {"parts": [{"thought": True, "text": "ignore"},
                                                               {"text": text[:20]}]}}]},
                      {"candidates": [{"content": {"parts": [{"text": text[20:]}]}, "finishReason": "STOP"}],
                       "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 100}}]
            return BytesIO(b"".join(b"data: "+json.dumps(chunk).encode()+b"\n\n" for chunk in chunks))

        with patch("chalk.teacher.build_opener") as opener:
            context = opener.return_value.open.return_value
            response = context.__enter__.return_value
            response.status = 200
            response.headers = {"Content-Type": "text/event-stream"}
            context.__enter__.side_effect = lambda: response
            streams = iter(map(native_stream, plans))

            def open_stream(*args, **kwargs):
                response.readline.side_effect = next(streams).readline
                return context

            opener.return_value.open.side_effect = open_stream
            crops = []
            tutor = Gemini("fixture", model="gemini-3.5-flash-lite")
            plan, frames, rejected = tutor.teach({"question": "Circle the part."}, original,
                lambda bounds: crops.append(bounds) or cropped, Event())
            requests = [item.args[0] for item in opener.return_value.open.call_args_list]
        self.assertEqual(crops, [tuple(box)])
        self.assertEqual(rejected, 0)
        self.assertEqual(tutor.last_usage[0]["prompt_tokens"], 120)
        self.assertEqual(prepare(plan[0].actions[0], {}, frames).rect, (34, 20.8, 35, 19.2))
        for request in requests:
            self.assertTrue(request.full_url.endswith("gemini-3.5-flash-lite:streamGenerateContent?alt=sse"))
            self.assertEqual(request.get_header("X-goog-api-key"), "fixture")
        payload = json.loads(requests[0].data)
        config = payload["generationConfig"]
        self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "MINIMAL"})
        self.assertIn("inspection_bbox", config["responseJsonSchema"]["properties"])
        self.assertIn("inlineData", payload["contents"][0]["parts"][-1])
        self.assertEqual(len(json.loads(requests[1].data)["contents"]), 2)

    def test_anonymous_probe_requests_a_key_without_calling_google(self):
        with patch("chalk.teacher.build_opener") as opener:
            with self.assertRaisesRegex(ValueError, "Enter a Gemini API key"):
                Gemini("").test_connection()
            opener.assert_not_called()

    def test_streamed_screenshot_lesson_uses_google_and_decodes_an_overlay(self):
        frame = Frame("capture", "fixture", (100, 80), (0, 0, 100, 80), (0, 0, 100, 80),
                      ({"id": "l1", "text": "A source line", "bbox": (50, 50, 350, 175)},))
        image = Image.new("RGB", (100, 80), "white")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        original = Screenshot(frame, image.size, buffer.getvalue(), "available", signature(image))
        segment = {"speech": "Here is the relevant line.", "actions": [{
            "tool": "annotate", "surface": "overlay", "anchor": "Here",
            "duration_ms": 500, "args_json": json.dumps({
                "id": "highlight", "kind": "highlight", "capture_id": "capture",
                "target": {"type": "ocr", "ids": ["l1"]},
            }),
        }]}
        lesson = json.dumps({"segments": [segment]})
        chunks = [
            {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}
            for piece in (lesson[:30], lesson[30:])
        ] + [{"choices": [{"delta": {}, "finish_reason": "stop"}]}]
        body = BytesIO(b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n"
                               for chunk in chunks) + b"data: [DONE]\n\n")
        emitted = []
        with patch("chalk.teacher.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.headers = {"Content-Type": "text/event-stream"}
            response.readline.side_effect = body.readline
            tutor = Gemini("fixture-gemini-key")
            plan, frames, rejected = tutor.teach(
                {"question": "Highlight this line"}, original, lambda *_: self.fail("Unexpected crop"),
                Event(), on_segment=lambda step, _: emitted.append(step))
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(opener.return_value.open.call_count, 1)
        self.assertEqual(request.full_url, Gemini.endpoint)
        self.assertEqual(request.full_url.split("/")[2], "generativelanguage.googleapis.com")
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-gemini-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "gemini-4-hydrogen")
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertNotIn("tools", payload)
        self.assertTrue(payload["messages"][1]["content"][-1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(emitted, list(plan))
        self.assertEqual(rejected, 0)
        self.assertEqual(prepare(plan[0].actions[0], {}, frames).kind, "highlight")

    def test_google_invalid_key_diagnostic_does_not_log_credentials(self):
        error = {"error": {"status": "INVALID_ARGUMENT", "message": "fixture-bad-key",
                            "details": [{"reason": "API_KEY_INVALID"}]}}
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            opener.return_value.open.side_effect = HTTPError(Gemini.endpoint, 400, "Bad Request", {},
                                                              BytesIO(json.dumps(error).encode()))
            with self.assertRaisesRegex(ProviderHTTPError, "Gemini rejected the API key"):
                Gemini("fixture-bad-key").test_connection()
        logged = "\n".join(logs.output)
        self.assertIn("gemini http_failure", logged)
        self.assertNotIn("fixture-bad-key", logged)
