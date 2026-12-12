"""Native desktop integration checks. Opt in with CHALK_TEST_DESKTOP=1."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "win32" and os.getenv("CHALK_TEST_DESKTOP") == "1",
                     "requires an interactive Windows desktop and Qt dependencies")
class WindowsDesktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_demo_windows_allow_capture_and_snipping_preserves_source(self):
        import ctypes
        from ctypes import wintypes
        from PySide6.QtCore import QSettings
        from chalk.ui import Tutor

        with TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder)/"demo.ini"), QSettings.Format.IniFormat)
            tutor = Tutor(self.app, diagnostic=True, settings=settings, demo_capture=True)
            try:
                tutor.open_board()
                affinity = ctypes.windll.user32.GetWindowDisplayAffinity
                affinity.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
                for widget in (tutor.panel, tutor.board, *tutor.overlays.values()):
                    value = wintypes.DWORD()
                    self.assertTrue(affinity(int(widget.winId()), ctypes.byref(value)))
                    self.assertEqual(value.value, 0)
                    self.assertFalse(widget.excluded)

                from PIL import Image
                from chalk import capture
                from chalk.model import Action, Frame

                overlay = tutor.overlays[self.app.primaryScreen()]
                rect = overlay.pixel_rect()
                raster = Image.new("RGB", rect[2:], "white")
                size = overlay.width(), overlay.height()
                frame = Frame("demo-frame", "test", size, rect, (0, 0, *size))
                baseline = capture.signature(raster)
                tutor.frames = {frame.id: frame}
                tutor.turn_image = (overlay, baseline, None, tutor.cancel)
                tutor.external = None
                tutor.samples[overlay] = baseline
                table = Action("draw_table", "overlay", {"id": "table", "capture_id": frame.id,
                    "bbox": [250, 250, 750, 750], "rows": [["A", "B"], ["0", "1"]]}, 100)

                sampled_affinities = []

                def internal_grab(_, **kwargs):
                    for widget in (tutor.panel, tutor.board, overlay):
                        value = wintypes.DWORD()
                        sampled_affinities.append(
                            value.value if affinity(int(widget.winId()), ctypes.byref(value)) else None)
                    return raster

                with patch("chalk.ui.windows.foreground", return_value=None):
                    handle = tutor.begin_action(table)
                    self.assertIsNotNone(handle)
                    tutor.update_action(handle, .7)
                    with patch("chalk.ui.capture.grab", side_effect=internal_grab) as grab:
                        tutor.watch()
                        self.wait_for(lambda: not tutor.watching)
                    grab.assert_called_once()
                    self.assertEqual(sampled_affinities, [0x11]*3)
                    self.assertEqual(tutor.finish_action(handle, True).status, "committed")
                value = wintypes.DWORD()
                self.assertTrue(affinity(int(overlay.winId()), ctypes.byref(value)))
                self.assertEqual(value.value, 0)
                table_object = overlay.scene.objects["table"]
                self.assertTrue(overlay.visible(table_object))
                changed_raster = Image.new("RGB", raster.size, "black")
                with patch("chalk.ui.windows.foreground", return_value=None), \
                        patch("chalk.ui.capture.grab", return_value=changed_raster):
                    tutor.watch()
                self.assertFalse(overlay.visible(table_object))

                tutor.external = 123
                with patch("chalk.ui.windows.foreground", return_value=456), \
                        patch("chalk.ui.windows.is_snipping_tool", return_value=True), \
                        patch.object(tutor, "invalidate") as invalidate:
                    tutor.watch()
                    invalidate.assert_not_called()
                    self.assertEqual(tutor.external, 123)
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for overlay in tutor.overlays.values():
                    overlay.hide()

    def test_fixture_overlay_and_whiteboard(self):
        from PySide6.QtCore import QPoint, QSettings, Qt
        from PySide6.QtTest import QTest
        from chalk import capture, windows
        from chalk.speech import Playback
        from chalk.model import Action, Segment
        from chalk.ui import DiagnosticSheet, Tutor

        app = self.app
        app.setApplicationName("Chalk test")
        with TemporaryDirectory() as settings_dir:
            settings = QSettings(str(Path(settings_dir)/"fixture.ini"), QSettings.Format.IniFormat)
            sheet = DiagnosticSheet()
            sheet.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            area = app.primaryScreen().availableGeometry()
            sheet.move(area.x()+125, area.y()+215)
            sheet.show()
            tutor = Tutor(app, diagnostic=True, provider="mock", settings=settings)
            sheet.raise_()
            sheet.activateWindow()
            tutor.panel.raise_()
            # Exercise the real timeline and painter without requiring a speaker in CI.
            def fake_play(text):
                job = Playback()
                job.started.set()
                job.finished.set()
                return job

            tutor.timeline.play = fake_play
            overlay = tutor.overlays[app.primaryScreen()]

            def highlight(_, context, original, crop, cancel):
                line = next(item for item in original.frame.ocr
                            if item["id"].startswith("l") and "capacitor stores" in item["text"].casefold())
                action = Action("annotate", "overlay", {"id": "testMark", "capture_id": original.frame.id,
                    "kind": "highlight", "target": {"type": "ocr", "ids": [line["id"]]}}, 400)
                return (Segment("The first marked line.", (action,)),), {original.frame.id: original.frame}, 0
            try:
                self.wait_for(lambda: sheet.isVisible() and overlay.isVisible())
                QTest.qWait(350)
                captured = capture.grab(overlay.pixel_rect())
                with ThreadPoolExecutor(max_workers=1) as pool:
                    found = pool.submit(capture.analyze, captured, "fixture", captured.size,
                                        overlay.pixel_rect()).result()
                self.assertTrue(any("capacitor stores" in item["text"].casefold() for item in found.frame.ocr),
                                f"Fixture text absent from the screenshot ({found.ocr_status}, "
                                f"{len(found.frame.ocr)} OCR entries)")
                self.assertTrue(overlay.excluded)
                self.assertTrue(tutor.panel.excluded)
                self.assertTrue(windows.click_through(int(overlay.winId())))
                tutor.set_tool("region")
                self.assertFalse(windows.click_through(int(overlay.winId())))
                start = sheet.mapToGlobal(QPoint(405, 300))-overlay.pos()
                end = sheet.mapToGlobal(QPoint(670, 407))-overlay.pos()
                QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(overlay, end)
                QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=end)
                self.assertIsNotNone(overlay.selection)

                tutor.panel.question.setText('Highlight "The capacitor stores electrical energy."')
                with patch("chalk.ui.Mock.teach", highlight):
                    QTest.keyClick(tutor.panel.question, Qt.Key.Key_Return)
                    self.wait_for(lambda: tutor.panel.state.text() == "Idle")
                self.assertTrue(any(obj.kind == "highlight" for obj in overlay.scene.objects.values()),
                                f"{tutor.panel.caption.text()} [{tutor.ocr_status}]")
                mark = next(obj for obj in overlay.scene.objects.values() if obj.kind == "highlight")
                self.assertTrue(overlay.visible(mark))
                center = sheet.mapToGlobal(QPoint(220, 184))-overlay.pos()
                self.assertLess(abs(mark.rect[1]-center.y()), 45)
                sheet.flip()
                self.wait_for(lambda: not overlay.visible(mark))

                tutor.set_tool("pen")
                QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(overlay, end)
                QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=end)
                context = tutor.context(overlay, "What is this?", (overlay.width(), overlay.height()))
                self.assertTrue(context["student_annotations"])

                overlay.selection = None
                tutor.panel.question.setText("Board diagnostic")
                QTest.keyClick(tutor.panel.question, Qt.Key.Key_Return)
                self.wait_for(lambda: tutor.board.canvas.scene.objects)
                self.assertTrue(tutor.board.isVisible())
                prior = set(tutor.board.canvas.scene.objects)
                self.wait_for(lambda: not tutor.timeline.active)

                def ongoing_play(text):
                    from threading import Thread

                    job = Playback(position=len(text))
                    job.started.set()

                    def wait_for_stop():
                        job.cancelled.wait(3)
                        job.finished.set()

                    Thread(target=wait_for_stop, daemon=True).start()
                    return job

                tutor.timeline.play = ongoing_play
                tutor.ask("Draw a timing waveform")
                self.wait_for(lambda: tutor.timeline.running)
                playback = tutor.timeline.playback
                self.assertFalse(playback.finished.is_set())
                self.wait_for(lambda: any(0 < progress < 1
                            for _, progress in tutor.board.canvas.preview.values()), timeout=.6)
                tutor.stop()
                self.assertTrue(playback.cancelled.is_set())
                self.assertTrue(playback.finished.wait(2))
                self.assertEqual(set(tutor.board.canvas.scene.objects), prior)
                self.assertFalse(tutor.board.canvas.preview)
                self.assertFalse(tutor.timeline.active)
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for overlay in tutor.overlays.values():
                    overlay.hide()
                sheet.hide()

    def test_fab_reveals_rail_and_question_without_moving(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from chalk.controls import Panel
        from chalk.ui import TOP

        def no_op(*_):
            pass

        owner = SimpleNamespace(**dict.fromkeys(("open_board", "set_tool", "edit_overlay",
                                                "open_settings", "listen", "release_mic",
                                                "stop", "ask_typed"), no_op))
        panel = Panel(owner, False, TOP)
        area = self.app.primaryScreen().availableGeometry()
        panel.place_fab(QPoint(area.right()-76, area.bottom()-76))
        panel.show()
        try:
            anchor = panel.fab.mapToGlobal(QPoint())
            self.assertEqual(panel.fab.width(), panel.fab.height())
            self.assertFalse(panel.fab.hitButton(QPoint(1, 1)))
            self.assertFalse(panel.rail.isVisible())
            QTest.mouseClick(panel.fab, Qt.MouseButton.LeftButton, pos=panel.fab.rect().center())
            self.assertTrue(panel.rail.isVisible())
            self.assertTrue(panel.mic.isVisible())
            self.assertFalse(panel.question.isVisible())
            QTest.mouseClick(panel.ask_button, Qt.MouseButton.LeftButton)
            self.assertTrue(panel.question.isVisible())
            self.assertEqual(panel.fab.mapToGlobal(QPoint()), anchor)
            panel.set_state("Teaching")
            panel.toggle()
            self.assertTrue(panel.stop_button.isVisible())
            self.assertFalse(panel.rail.isVisible())
            self.assertEqual(panel.fab.mapToGlobal(QPoint()), anchor)
        finally:
            panel.hide()

    def test_settings_reopen_with_masked_key_and_no_rewrite(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit, QPushButton
        from chalk.ui import Settings

        owner = SimpleNamespace(panel=None, provider="subq", key="fixture-saved-key", voice_id="",
                                rate=0, volume=100, language="", pen_width=3, highlight_width=15,
                                pen_opacity=1., highlight_opacity=.38, pen_color="#237edb",
                                highlight_color="#f4c52b")
        dialog = Settings(owner, [])
        dialog.show()
        try:
            self.assertEqual(dialog.key.text(), owner.key)
            self.assertEqual(dialog.key.echoMode(), QLineEdit.EchoMode.Password)
            self.assertNotEqual(dialog.key.displayText(), owner.key)
            reveal = next(item for item in dialog.findChildren(QPushButton) if item.text() == "Show")
            QTest.mouseClick(reveal, Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.key.displayText(), owner.key)
            QTest.mouseClick(reveal, Qt.MouseButton.LeftButton)
            self.assertNotEqual(dialog.key.displayText(), owner.key)
            with patch("chalk.ui.windows.save_key") as save:
                dialog.accept()
                save.assert_not_called()
        finally:
            dialog.hide()

    def test_switching_to_gemini_loads_and_saves_only_its_key(self):
        from chalk.ui import Settings

        owner = SimpleNamespace(panel=None, provider="subq", key="saved-subq", voice_id="",
                                rate=0, volume=100, language="", pen_width=3, highlight_width=15,
                                pen_opacity=1., highlight_opacity=.38, pen_color="#237edb",
                                highlight_color="#f4c52b")
        dialog = Settings(owner, [])
        with (patch("chalk.ui.windows.read_key", side_effect=["saved-gemini", "replacement-gemini"]) as read,
              patch("chalk.ui.windows.save_key") as save):
            dialog.provider.setCurrentIndex(dialog.provider.findData("gemini"))
            self.assertEqual(dialog.key.text(), "saved-gemini")
            dialog.key.setText("replacement-gemini")
            dialog.accept()
        self.assertEqual(dialog.saved_key, "replacement-gemini")
        self.assertEqual(owner.key, "saved-subq")
        self.assertEqual([call.args for call in read.call_args_list], [("gemini",), ("gemini",)])
        save.assert_called_once_with("replacement-gemini", "gemini")

    def test_grounded_overlay_draws_and_reports_an_expired_source(self):
        from PIL import Image
        from PySide6.QtCore import QSettings
        from chalk import capture, windows
        from chalk.model import Action, Frame
        from chalk.ui import Tutor

        with TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder)/"overlay-test.ini"), QSettings.Format.IniFormat)
            tutor = Tutor(self.app, diagnostic=True, provider="mock", settings=settings)
            overlay = tutor.overlays[self.app.primaryScreen()]
            # Keep the synthetic annotation off the real desktop.
            overlay.hide()
            overlay.excluded = False
            width, height = overlay.width(), overlay.height()
            frame = Frame("fixture", "screen", (width, height), overlay.pixel_rect(),
                          (0, 0, width, height),
                          ({"id": "l1", "bbox": (120, 200, 390, 240), "text": "Fixture line"},))
            original = capture.signature(Image.new("RGB", (width, height), "white"))
            tutor.turn_image = overlay, original, windows.foreground() or tutor.external, tutor.cancel
            tutor.frames = {frame.id: frame}
            tutor.samples[overlay] = original
            action = Action("annotate", "overlay", {"id": "label", "capture_id": frame.id,
                "kind": "highlight", "target": {"type": "ocr", "ids": ["l1"]}}, 200)
            try:
                blank = overlay.grab().toImage()
                handle = tutor.begin_action(action)
                self.assertIsNotNone(handle)
                tutor.finish_action(handle, True)
                self.assertTrue(overlay.visible(overlay.scene.objects["label"]))
                self.assertNotEqual(overlay.grab().toImage(), blank)
                focused = Action("annotate", "overlay", {**action.args, "id": "focus", "focus": True}, 200)
                tutor.finish_action(tutor.begin_action(focused), True)
                self.assertIn("focus", overlay.focus)
                self.assertNotIn("focus", overlay.scene.objects)
                tutor.record("The selected line.", True)
                self.assertFalse(overlay.focus)
                code = Action("write_code", "overlay", {"id": "onScreenCode", "capture_id": frame.id,
                    "text": "def example():\n    return 2", "target": {"type": "visual_region",
                    "coordinate_space": "normalized_1000", "confidence": "high",
                    "bbox": [410, 110, 840, 390]}}, 200)
                on_screen = tutor.begin_action(code)
                self.assertIs(on_screen[0], overlay)
                tutor.finish_action(on_screen, True)
                tutor.invalidate(overlay)
                with self.assertLogs("chalk", "WARNING") as logs:
                    self.assertIsNone(tutor.begin_action(action))
                self.assertIn("reason=source_unavailable", "\n".join(logs.output))
                fallback = tutor.begin_action(code)
                self.assertIs(fallback[0], tutor.board.canvas)
                tutor.finish_action(fallback, True)
                self.assertEqual(tutor.board.canvas.scene.objects["onScreenCode"].kind, "code")
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for layer in tutor.overlays.values():
                    layer.hide()

    def test_runtime_repairs_a_missing_wire_without_replacing_committed_components(self):
        import json
        from io import BytesIO
        from PIL import Image
        from PySide6.QtCore import QSettings
        from chalk.capture import Screenshot, signature
        from chalk.execution import ExecutionOutcome
        from chalk.model import Action, Frame, Object, Segment
        from chalk.speech import Playback
        from chalk.teacher import Gemini, TurnBudget
        from chalk.ui import Tutor

        with TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder)/"repair.ini"), QSettings.Format.IniFormat)
            tutor = Tutor(self.app, diagnostic=True, settings=settings)
            overlay = tutor.overlays[self.app.primaryScreen()]
            a, b = Object("r", "resistor", (60, 70, 95, 85)), Object("c", "capacitor", (380, 70, 95, 85))
            tutor.board.canvas.scene.put(a)
            tutor.board.canvas.scene.put(b)
            tutor.history = [{"role": "student", "text": "Connect the resistor to the capacitor."}]
            wire = Action("connect", "whiteboard", {"id": "wire", "from_id": "r", "from_pin": "b",
                "to_id": "c", "to_pin": "a"}, 100)
            tutor.execution.expect(Segment("A connection.", (wire,)))
            tutor.execution.report(wire, ExecutionOutcome("failed", "missing_endpoint"))
            image = Image.new("RGB", (100, 80), "white")
            encoded = BytesIO()
            image.save(encoded, "PNG")
            original = Screenshot(Frame("fixture", "test", image.size, (0, 0, 100, 80),
                                        (0, 0, 100, 80)), image.size, encoded.getvalue(), "available",
                                  signature(image))
            requests = []

            def transport(payload):
                requests.append(payload)
                return {"choices": [{"message": {"content": json.dumps({"segments": [{
                    "speech": "Here is the wire.", "actions": [{"tool": "connect", "surface": "whiteboard",
                    "anchor": "wire", "duration_ms": 100, "args": wire.args}]}]})}}]}

            def play(_):
                job = Playback()
                job.finished.set()
                return job

            tutor.timeline.play = play
            tutor.repair_source = (Gemini("fixture-key", transport, model="gemini-3.5-flash-lite"),
                                   original, overlay, None, ("fixture", image.size, (0, 0, 100, 80)),
                                   "", TurnBudget())
            try:
                tutor.idle()
                self.wait_for(lambda: tutor.execution.status() == "complete" and not tutor.timeline.active)
                self.assertEqual(len(requests), 1)
                self.assertEqual(tutor.board.canvas.scene.objects["r"], a)
                self.assertEqual(tutor.board.canvas.scene.objects["c"], b)
                self.assertEqual(tutor.board.canvas.scene.objects["wire"].ends, ("r", "b", "c", "a"))
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for layer in tutor.overlays.values():
                    layer.hide()

    def test_full_whiteboard_scrolls_to_unclipped_code_on_a_fresh_sheet(self):
        from PySide6.QtCore import QSettings
        from chalk.drawing import text_layout
        from chalk.model import Action, Object
        from chalk.ui import Tutor

        with TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder)/"scroll-test.ini"), QSettings.Format.IniFormat)
            tutor = Tutor(self.app, diagnostic=True, provider="mock", settings=settings)
            tutor.board.canvas.scene.put(Object("existing", "rectangle", (80, 410, 740, 190)))
            code = "def total(values):\n    result = 0\n" + "\n".join(
                f"    result += {index}" for index in range(30)) + "\n    return result"
            step = Action("write_code", "whiteboard", {"id": "implementation",
                "bbox": [70, 80, 930, 150], "text": code}, 0)
            try:
                handle = tutor.begin_action(step)
                self.assertIsNotNone(handle)
                tutor.finish_action(handle, True)
                obj = tutor.board.canvas.scene.objects["implementation"]
                self.assertEqual(obj.label, code)
                self.assertGreater(obj.rect[1], 650)
                _, needed = text_layout(code, "code", round(obj.rect[2])-24)
                self.assertGreaterEqual(obj.rect[3], needed+20)
                bar = tutor.board.scroll.verticalScrollBar()
                self.wait_for(lambda: bar.maximum() > 0 and bar.value() > 0)
                self.assertIn("existing", tutor.board.canvas.scene.objects)
                self.assertFalse(tutor.board.canvas.grab().isNull())
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for overlay in tutor.overlays.values():
                    overlay.hide()

    def test_same_segment_nor_gates_and_wire_are_drawn(self):
        from PySide6.QtCore import QSettings
        from chalk.model import Action, Segment
        from chalk.speech import Playback
        from chalk.ui import Tutor

        with TemporaryDirectory() as folder:
            settings = QSettings(str(Path(folder)/"board-test.ini"), QSettings.Format.IniFormat)
            tutor = Tutor(self.app, diagnostic=True, provider="mock", settings=settings)

            def fake_play(_):
                playback = Playback()
                playback.started.set()
                playback.finished.set()
                return playback

            tutor.timeline.play = fake_play
            left = Action("draw_component", "whiteboard",
                          {"id": "left", "kind": "nor", "bbox": [100, 200, 300, 400]}, 500)
            right = Action("draw_component", "whiteboard",
                           {"id": "right", "kind": "nor", "bbox": [600, 260, 800, 460]}, 550)
            wire = Action("connect", "whiteboard",
                          {"id": "wire", "from_id": "left", "from_pin": "out",
                           "to_id": "right", "to_pin": "a"}, 75)
            try:
                tutor.plan_ready(((Segment("Connect these NOR gates.", (wire, left, right)),), {}, 0), tutor.cancel)
                self.wait_for(lambda: not tutor.timeline.active)
                self.assertTrue(tutor.board.isVisible())
                self.assertEqual(set(tutor.board.canvas.scene.objects), {"left", "right", "wire"})
                self.assertEqual(tutor.drawings_completed, 3)
            finally:
                tutor.stop()
                tutor.timer.stop()
                tutor.watch_timer.stop()
                tutor.board.hide()
                tutor.panel.hide()
                for overlay in tutor.overlays.values():
                    overlay.hide()

    def test_qpainter_renders_every_board_primitive(self):
        from PySide6.QtGui import QColor, QImage, QPainter
        from chalk.drawing import render
        from chalk.model import Action, SHAPES, TERMINALS, prepare

        specs = [("draw_shape", {"kind": kind}) for kind in sorted(SHAPES)]
        specs += [("draw_component", {"kind": kind, "label": "T"}) for kind in sorted(TERMINALS)]
        specs += [("write", {"text": "Text"}), ("write_math", {"text": "V = I × R"}),
                  ("draw_path", {}), ("draw_waveform", {}), ("plot_graph", {}),
                  ("draw_table", {"rows": [["A", "B"], ["0", "1"]]})]
        for tool, extra in specs:
            with self.subTest(tool=tool, extra=extra):
                args = {"id": "item", "bbox": [130, 120, 580, 460],
                        "points": [[0, 300], [450, 100], [700, 900], [1000, 400]], **extra}
                item = prepare(Action(tool, "whiteboard", args, 500), {}, {})
                image = QImage(800, 420, QImage.Format.Format_ARGB32)
                image.fill(QColor("white"))
                before = bytes(image.constBits())
                painter = QPainter(image)
                try:
                    painter.setClipRect(image.rect())
                    render(painter, item, {}, .55)
                    render(painter, item, {})
                finally:
                    painter.end()
                self.assertNotEqual(before, bytes(image.constBits()))

    def wait_for(self, predicate, timeout=9):
        from PySide6.QtTest import QTest

        deadline = monotonic()+timeout
        while monotonic() < deadline:
            if predicate():
                return
            QTest.qWait(25)
        self.assertTrue(predicate(), "Chalk did not reach the expected desktop state")
