from io import BytesIO
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from chalk.teacher import ENDPOINT, Savant, SubQHTTPError


class SubQDiagnostics(unittest.TestCase):
    def test_slow_reasoning_uses_first_backup_step_and_cancels_original(self):
        client = Savant("fixture-key")
        token_stopped = Event()
        used = []
        payload = {"messages": [{"role": "user", "content": "A harmless fixture."}]}
        step = {"speech": "The first useful step.", "actions": []}
        result = {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"segments": [step]})}}]}

        def request(body, purpose, timeout, on_content, cancel):
            if len(body["messages"]) == 1:
                cancel.stop.wait(2)
                if cancel.is_set():
                    token_stopped.set()
                return result
            on_content(json.dumps({"segments": [step]}))
            return result

        with patch("chalk.teacher.HEDGE_DELAY", .01), patch.object(client, "_request", request):
            self.assertEqual(client._first_stream(payload, Event(), used.append), result)
        self.assertEqual(used, [step])
        self.assertTrue(token_stopped.wait(1))

    def test_http_success_logs_finish_reason_and_token_counts_without_generated_text(self):
        body = {"choices": [{"finish_reason": "length", "message": {
            "content": None, "reasoning_content": "private model reasoning",
        }}], "usage": {"prompt_tokens": 123, "completion_tokens": 7500,
                       "completion_tokens_details": {"reasoning_tokens": 7500}}}
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps(body).encode()
            Savant("fixture")._post({})
        logged = "\n".join(logs.output)
        self.assertIn("finish_reason=length prompt_tokens=123 completion_tokens=7500 reasoning_tokens=7500",
                      logged)
        self.assertNotIn("private model reasoning", logged)

    def test_connection_without_key_reports_reachability_on_expected_401(self):
        client = Savant("")
        response = HTTPError(ENDPOINT, 401, "Unauthorized", {},
                             BytesIO(b'{"error":{"code":"invalid_api_key"}}'))
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            opener.return_value.open.side_effect = response
            self.assertIn("SubQ is reachable", client.test_connection())
        request = opener.return_value.open.call_args.args[0]
        self.assertFalse(request.has_header("Authorization"))
        self.assertIn("http=401 code=invalid_api_key", "\n".join(logs.output))

    def test_rejected_key_is_distinct_from_transport_failure(self):
        key = "fake-private-key"
        response = HTTPError(ENDPOINT, 401, "Unauthorized", {},
                             BytesIO(b'{"error":{"code":"invalid_api_key","message":"fake-private-key"}}'))
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            opener.return_value.open.side_effect = response
            with self.assertRaisesRegex(SubQHTTPError, "rejected the API key.*401"):
                Savant(key).test_connection()
        self.assertNotIn(key, "\n".join(logs.output))

    def test_dns_diagnostics_omit_key_payload_and_raw_exception(self):
        key = "fake-secret-key"
        question = "private lesson question"
        payload = {"messages": [{"content": question}, {"content": "private image data"}]}
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            opener.return_value.open.side_effect = URLError(socket.gaierror(11001, "private proxy detail"))
            with self.assertRaisesRegex(ValueError, "could not look up SubQ"):
                Savant(key)._post(payload)
        logged = "\n".join(logs.output)
        self.assertIn("category=dns", logged)
        self.assertNotIn("private", logged)
        self.assertNotIn(key, logged)
        self.assertNotIn(question, logged)

    def test_timeout_is_distinct_from_rejected_key(self):
        with patch("chalk.teacher.build_opener") as opener, self.assertLogs("chalk", "INFO") as logs:
            opener.return_value.open.side_effect = TimeoutError("private socket details")
            with self.assertRaisesRegex(ValueError, "timeout"):
                Savant("fake-key")._post({})
        self.assertIn("category=timeout", "\n".join(logs.output))
