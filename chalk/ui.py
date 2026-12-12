from dataclasses import asdict, replace
import json
from math import ceil
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QEvent, QObject, QPoint, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QTabWidget,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from . import capture, speech, windows
from .controls import FLOAT_STYLE, Panel
from .diagnostics import log, log_path, visual_trace
from .drawing import Canvas, bounds, fit_board_text, text_layout
from .execution import ExecutionOutcome, VisualExecution
from .model import BOARD_SIZE, Object, bbox, prepare
from .teacher import GEMINI_MODELS, PROVIDERS, Cancelled, Mock, TurnBudget, check_cancel, make_provider
from .visual_plan import validation_reason
from .timeline import DEFER_DRAWING, Timeline


TOP = Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
NO_FOCUS = Qt.WindowType.WindowDoesNotAcceptFocus
STYLE = """
QWidget { font: 10pt 'Segoe UI'; color: #24333f; }
QWidget#panel, QDialog { background: #f3f6f7; }
QPushButton { background: #ffffff; color: #24333f; border: 1px solid #cdd8de;
    border-radius: 8px; padding: 5px 11px; min-height: 23px; }
QPushButton:hover { background: #e8f3f0; }
QPushButton:checked, QPushButton#saveSettings { background: #d8f1e9; border-color: #82b7a8; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: white; border: 1px solid #cfdae0;
    border-radius: 7px; padding: 5px 8px; min-height: 23px; }
QLineEdit:focus { border-color: #548d7d; }
QComboBox::drop-down { border: none; width: 25px; }
QCheckBox::indicator { background: #ffffff; border: 1px solid #a4b5be; border-radius: 3px;
    width: 14px; height: 14px; }
QCheckBox::indicator:checked { background: #418d79; border: 3px solid #c8eee2; }
QLabel#caption { background: #e2efec; padding: 8px; border-radius: 8px; }
QLabel#settingsTitle { color: #17262c; font-size: 16pt; font-weight: 650; }
QLabel#settingsHelp { color: #506473; }
QLabel#settingsError { color: #902c39; background: #fbecee; padding: 8px; border-radius: 7px; }
QTabWidget::pane { background: #fff; border: 1px solid #d7e0e4; border-radius: 9px; top: -1px; }
QTabBar::tab { background: #f3f6f7; color: #526674; padding: 7px 12px; }
QTabBar::tab:selected { color: #14493b; background: #d8f1e9; border-radius: 7px; }
"""


def button(text, handler=None, checkable=False, tip=""):
    widget = QPushButton(text)
    widget.setCheckable(checkable)
    if handler:
        widget.clicked.connect(handler)
    if tip:
        widget.setToolTip(tip)
    return widget


class Overlay(Canvas):
    def __init__(self, screen, *, demo_capture=False):
        super().__init__(overlay=True)
        self.screen_ref = screen
        self.setWindowFlags(TOP | Qt.WindowType.FramelessWindowHint | NO_FOCUS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setGeometry(screen.geometry())
        self.show()
        self.lower()
        self.excluded = windows.exclude(int(self.winId()), enabled=not demo_capture)
        self.configure("", initial=True)
        screen.geometryChanged.connect(self.setGeometry)

    def configure(self, tool, initial=False):
        if not initial and self.tool == tool:
            return
        self.drag.clear()
        self.tool = tool
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not tool)
        windows.click_through(int(self.winId()), not tool)
        self.update()

    def pixel_rect(self):
        return windows.monitor_pixels(int(self.winId()))


class Board(QWidget):
    def __init__(self, owner):
        super().__init__(None, TOP | Qt.WindowType.WindowMinMaxButtonsHint | Qt.WindowType.WindowCloseButtonHint)
        self.owner = owner
        self.setObjectName("panel")
        self.setWindowTitle("Chalk Whiteboard")
        self.resize(890, 655)
        self.setMinimumSize(510, 320)
        self.canvas = Canvas()
        self.canvas.on_edit = owner.save_board
        root = QVBoxLayout(self)
        tools = QHBoxLayout()
        root.addLayout(tools)
        self.tools = {}
        for label, key in (("Pen", "pen"), ("Highlight", "highlight"), ("Move", "move"), ("Erase", "erase")):
            self.tools[key] = button(label, lambda checked, key=key: self.choose(key), True)
            tools.addWidget(self.tools[key])
        self.choose("pen")
        tools.addStretch()
        for label, slot in (("Undo", self.canvas.scene.undo), ("Redo", self.canvas.scene.redo),
                            ("Clear", self.canvas.scene.clear)):
            tools.addWidget(button(label, lambda _=False, slot=slot: self.change(slot)))
        self.full = button("Full screen", self.toggle_full)
        tools.addWidget(self.full)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.canvas)
        self.scroll.viewport().installEventFilter(self)
        root.addWidget(self.scroll, 1)
        self.caption = QLabel()
        self.caption.setObjectName("caption")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setFixedHeight(54)
        policy = self.caption.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.caption.setSizePolicy(policy)
        self.caption.hide()
        root.addWidget(self.caption)
        self.refresh_extent()

    def eventFilter(self, obj, event):
        if obj is self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            self.refresh_extent()
        return super().eventFilter(obj, event)

    def refresh_extent(self):
        width, height = BOARD_SIZE
        bottom = max((obj.rect[1]+obj.rect[3]+12 for obj in self.canvas.scene.objects.values()), default=0)
        for obj, _ in self.canvas.preview.values():
            bottom = max(bottom, obj.rect[1]+obj.rect[3]+12)
        self.canvas.logical_height = max(height, ceil(bottom/height)*height)
        self.canvas.setMinimumHeight(ceil(self.canvas.logical_height*self.scroll.viewport().width()/width))

    def reveal(self, obj):
        self.refresh_extent()
        if obj.ends:
            return
        top = int(obj.rect[1]*self.canvas.viewport()[2])
        bar = self.scroll.verticalScrollBar()
        if not bar.value() <= top < bar.value()+self.scroll.viewport().height()-44:
            QTimer.singleShot(0, lambda: bar.setValue(max(0, top-24)))

    def choose(self, key):
        self.canvas.tool = key
        for name, widget in self.tools.items():
            widget.setChecked(name == key)

    def change(self, operation):
        operation()
        self.canvas.update()
        self.owner.save_board()

    def toggle_full(self):
        self.present("whiteboard" if self.isFullScreen() else "fullscreen")

    def present(self, mode, passive=False):
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, passive)
        if mode == "fullscreen":
            self.showFullScreen()
        elif not self.isVisible() or self.isMinimized() or self.isFullScreen():
            self.showNormal()
        self.full.setText("Exit full screen" if self.isFullScreen() else "Full screen")
        self.excluded = windows.exclude(int(self.winId()), enabled=not self.owner.demo_capture)
        self.raise_()
        self.owner.panel.raise_()
        if not passive:
            self.activateWindow()

    def closeEvent(self, event):
        self.hide()
        event.ignore()


class Settings(QDialog):
    def __init__(self, owner, installed):
        super().__init__(owner.panel, TOP)
        self.owner = owner
        self.setWindowTitle("Chalk Settings")
        self.setMinimumWidth(450)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)
        title = QLabel("Chalk settings")
        title.setObjectName("settingsTitle")
        root.addWidget(title)
        tabs = self.tabs = QTabWidget()
        root.addWidget(tabs)
        form = self.tab(tabs, "AI provider")
        self.provider = QComboBox()
        for provider, engine in PROVIDERS.items():
            self.provider.addItem(engine.name, provider)
        self.provider.setCurrentIndex(self.provider.findData(owner.provider))
        form.addRow("Provider", self.provider)
        self.gemini_model = QComboBox()
        self.gemini_model.addItems(GEMINI_MODELS)
        self.gemini_model.setCurrentText(getattr(owner, "gemini_model", GEMINI_MODELS[0]))
        form.addRow("Gemini model", self.gemini_model)
        self.key = QLineEdit()
        self.key.setAccessibleName("API key")
        self.key.setMaxLength(1024)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        self.reveal = button("Show", checkable=True)
        self.reveal.setAutoDefault(False)
        self.reveal.toggled.connect(self.show_key)
        key_row.addWidget(self.reveal)
        form.addRow("API key", key_row)
        self.key_status = QLabel()
        self.key_status.setObjectName("settingsHelp")
        self.key_status.setWordWrap(True)
        form.addRow("", self.key_status)
        self.remove = QCheckBox("Remove saved key")
        self.remove.toggled.connect(self.update_key_controls)
        form.addRow(self.remove)
        notice = QLabel("When you ask a question, the selected online provider receives the study screenshot and context. "
                        "Mock stays offline.")
        notice.setObjectName("settingsHelp")
        notice.setWordWrap(True)
        form.addRow(notice)
        self.error = QLabel()
        self.error.setObjectName("settingsError")
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        form.addRow(self.error)
        self.error.hide()
        form = self.tab(tabs, "Voice")
        self.voices = QComboBox()
        self.voices.addItem("Windows default", "")
        for key, label in installed:
            self.voices.addItem(label, key)
        self.voices.setCurrentIndex(max(0, self.voices.findData(owner.voice_id)))
        form.addRow("SAPI voice", self.voices)
        self.rate = self.spin(form, "Voice speed", owner.rate, -10, 10)
        self.volume = self.spin(form, "Volume", owner.volume, 0, 100)
        self.ocr = QLineEdit(owner.language)
        self.ocr.setPlaceholderText("Windows display languages")
        form = self.tab(tabs, "Screen & ink")
        form.addRow("OCR language", self.ocr)
        self.pen_width = self.spin(form, "Pen width", owner.pen_width, 1, 20)
        self.highlight_width = self.spin(form, "Highlighter width", owner.highlight_width, 5, 40)
        self.pen_opacity = self.opacity(form, "Pen opacity", owner.pen_opacity)
        self.highlight_opacity = self.opacity(form, "Highlighter opacity", owner.highlight_opacity)
        self.colors = {"Pen color": owner.pen_color, "Highlighter color": owner.highlight_color}
        for label in self.colors:
            color = button(self.colors[label])
            color.clicked.connect(lambda _=False, label=label, color=color: self.pick(label, color))
            form.addRow(label, color)
        form = self.tab(tabs, "Diagnostics")
        help_text = QLabel("Chalk writes local logs automatically. Logs contain error codes and request "
                           "timing. The connection test sends a fixed test message using the key entered above. "
                           "It sends no study content.")
        help_text.setObjectName("settingsHelp")
        help_text.setWordWrap(True)
        form.addRow(help_text)
        self.connection = button("Test provider connection", self.test_connection)
        self.connection.setAutoDefault(False)
        form.addRow(self.connection)
        open_logs = button("Open log folder", self.open_logs)
        open_logs.setAutoDefault(False)
        form.addRow(open_logs)
        self.diagnostic_result = QLabel()
        self.diagnostic_result.setWordWrap(True)
        self.diagnostic_result.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.diagnostic_result)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        quit_button = buttons.addButton("Quit Chalk", QDialogButtonBox.ButtonRole.DestructiveRole)
        quit_button.clicked.connect(QApplication.instance().quit)
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("saveSettings")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.provider.currentIndexChanged.connect(self.load_provider_key)
        self.load_provider_key()

    def tab(self, tabs, label):
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(13, 14, 13, 14)
        form.setSpacing(9)
        tabs.addTab(page, label)
        return form

    def accept(self):
        selected = self.provider.currentData()
        key = self.key.text().strip()
        self.error.hide()
        self.saved_key = self.original_key
        if selected != "mock" and (self.remove.isChecked() or (key and key != self.original_key)):
            if not self.remove.isChecked() and not self.valid_key(key):
                self.show_key_error("Paste the API key without spaces or line breaks.")
                return
            try:
                windows.save_key("" if self.remove.isChecked() else key, selected)
                self.saved_key = windows.read_key(selected)
                log.info("credential change provider=%s removed=%s configured=%s",
                         selected, self.remove.isChecked(), bool(self.saved_key))
            except Exception as exc:
                code = getattr(exc, "winerror", None)
                log.warning("credential change_failed provider=%s type=%s winerror=%s",
                            selected, type(exc).__name__, code)
                self.show_key_error(f"Windows Credential Manager returned error {code}."
                                    if code is not None else "Windows could not save the credential.")
                return
        super().accept()

    def load_provider_key(self):
        selected = self.provider.currentData()
        self.gemini_model.setEnabled(selected == "gemini")
        self.connection_check = None
        self.diagnostic_result.clear()
        self.error.hide()
        self.reveal.setChecked(False)
        self.remove.setChecked(False)
        self.original_key = ""
        if selected != "mock":
            try:
                self.original_key = self.owner.key if selected == self.owner.provider else windows.read_key(selected)
            except Exception as exc:
                log.warning("credential read_failed provider=%s type=%s", selected, type(exc).__name__)
                self.show_key_error("Windows could not read this provider’s saved credential.")
        self.key.setText(self.original_key)
        self.key.setPlaceholderText("Paste this provider’s API key")
        self.key_status.setText("" if selected == "mock" else "This provider’s key is stored separately in Windows Credential Manager.")
        self.remove.setEnabled(selected != "mock")
        self.connection.setEnabled(selected != "mock")
        self.update_key_controls()

    def update_key_controls(self):
        enabled = self.provider.currentData() != "mock" and not self.remove.isChecked()
        self.key.setEnabled(enabled)
        self.reveal.setEnabled(enabled)
        if not enabled:
            self.reveal.setChecked(False)

    def show_key_error(self, message):
        self.tabs.setCurrentIndex(0)
        self.error.setText(message)
        self.error.show()
        self.key.setFocus()

    @staticmethod
    def valid_key(key):
        return all(33 <= ord(char) <= 126 for char in key)

    def show_key(self, visible):
        self.key.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self.reveal.setText("Hide" if visible else "Show")

    def open_logs(self):
        path = log_path()
        if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            self.diagnostic_result.setText("The local log folder could not be opened.")

    def test_connection(self):
        selected = self.provider.currentData()
        if selected == "mock":
            return
        key = "" if self.remove.isChecked() else self.key.text().strip()
        if not self.valid_key(key):
            self.show_key_error("Paste the API key without spaces or line breaks.")
            return
        engine = make_provider(selected, key, self.gemini_model.currentText())
        check = self.connection_check = object()
        self.connection.setEnabled(False)
        self.diagnostic_result.setText(f"Checking {engine.name}…")

        def done(message):
            if self.connection_check is check:
                self.connection.setEnabled(True)
                self.diagnostic_result.setText(message)

        self.owner.worker(engine.test_connection, done,
                          lambda exc: done(str(exc) if isinstance(exc, ValueError)
                                           else "The connection test could not run. See the local log."))

    def showEvent(self, event):
        super().showEvent(event)
        windows.exclude(int(self.winId()))

    def pick(self, label, widget):
        color = QColorDialog.getColor(QColor(self.colors[label]), self, label,
                                      QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            widget.setText(color.name())
            self.colors[label] = color.name()

    def spin(self, form, label, value, lower, upper):
        widget = QSpinBox()
        widget.setRange(lower, upper)
        widget.setValue(value)
        form.addRow(label, widget)
        return widget

    def opacity(self, form, label, value):
        widget = QDoubleSpinBox()
        widget.setRange(.1, 1)
        widget.setSingleStep(.05)
        widget.setValue(value)
        form.addRow(label, widget)
        return widget


class Tutor(QObject):
    dispatch = Signal(object)

    def __init__(self, app, diagnostic=False, provider=None, settings=None, gemini_model=None, *,
                 demo_capture=False):
        super().__init__()
        self.app = app
        self.demo_capture = demo_capture
        self.dispatch.connect(self.call_gui)
        app.setStyleSheet(STYLE + FLOAT_STYLE)
        self.settings = (settings if settings is not None else
                         QSettings("Chalk", "Diagnostics" if diagnostic else "Chalk"))
        selected = provider or self.settings.value("provider", "mock")
        self.provider = selected if selected in PROVIDERS else "mock"
        selected_model = gemini_model or self.settings.value("gemini_model", GEMINI_MODELS[0])
        self.gemini_model = selected_model if selected_model in GEMINI_MODELS else GEMINI_MODELS[0]
        try:
            self.key = windows.read_key(self.provider) if self.provider != "mock" else ""
        except Exception as exc:
            self.key = ""
            log.warning("credential read_failed type=%s winerror=%s",
                        type(exc).__name__, getattr(exc, "winerror", None))
        log.info("provider initialized provider=%s key_configured=%s",
                 self.provider, bool(self.key))
        self.voice_id = self.settings.value("voice", "")
        self.rate = self.settings.value("rate", 0, int)
        self.volume = self.settings.value("volume", 100, int)
        self.language = self.settings.value("ocr", "")
        self.pen_color = self.settings.value("pen_color", "#237edb")
        self.highlight_color = self.settings.value("highlight_color", "#f4c52b")
        self.pen_width = self.settings.value("pen_width", 3, int)
        self.highlight_width = self.settings.value("highlight_width", 15, int)
        self.pen_opacity = self.settings.value("pen_opacity", 1., float)
        self.highlight_opacity = self.settings.value("highlight_opacity", .38, float)
        self.external = windows.foreground()
        self.overlays = {}
        self.anchor_overlay = None
        self.ink_foreground = {}
        self.samples = {}
        self.ink_baseline = {}
        self.sources = {}
        self.watching = False
        self.prewarming = False
        self.capture_pending = False
        self.queued_question = ""
        self.turn_image = None
        self.board_origin = None
        self.board_aliases = {}
        self.visual_notice = ""
        self.teaching_error = ""
        self.drawings_completed = 0
        self.submitted_at = None
        self.ocr_status = ""
        self.frames = {}
        self.execution = VisualExecution()
        self.repair_source = None
        self.last_visual_failure = ""
        self.completed = []
        self.history = self.load_json("history", [])
        self.cancel = Event()
        self.released = Event()
        self.listen_job = None
        self.panel = Panel(self, diagnostic, TOP, demo_capture=self.demo_capture)
        self.prepare_timer = QTimer(self)
        self.prepare_timer.setSingleShot(True)
        self.prepare_timer.setInterval(180)
        self.prepare_timer.timeout.connect(self.prepare_context)
        self.panel.question.textEdited.connect(lambda text: self.prepare_timer.start()
                                               if text.strip() else self.prepare_timer.stop())
        self.board = Board(self)
        for entry in self.load_json("board", []):
            # JSON arrays restore tuple-valued vector fields used by the renderer.
            try:
                for field in ("rect", "points", "cells", "ends", "areas", "line_direction"):
                    if field in entry:
                        entry[field] = tuple(tuple(x) if isinstance(x, list) else x for x in entry[field])
                obj = fit_board_text(Object(**entry))
                self.board.canvas.scene.objects[obj.id] = obj
            except (KeyError, TypeError, ValueError):
                continue
        self.board.refresh_extent()
        for screen in app.screens():
            self.add_screen(screen)
        app.screenAdded.connect(self.add_screen)
        app.screenRemoved.connect(self.remove_screen)
        self.apply_ink(self.board.canvas)
        self.timeline = Timeline(self.play, self.begin_action, self.update_action, self.finish_action,
                                 self.caption, self.record, self.idle, outcome=self.visual_outcome,
                                 precheck=self.precheck_visual)
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.timeline.tick)
        self.timer.start()
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(260)
        self.watch_timer.timeout.connect(self.watch)
        self.watch_timer.start()
        app.aboutToQuit.connect(self.stop)
        self.panel.source.setText(self.source_name())
        area = app.primaryScreen().availableGeometry()
        self.panel.place_fab(QPoint(area.right()-77, area.bottom()-77))
        self.panel.show()

    def call_gui(self, callback):
        callback()

    def worker(self, task, success, fail):
        def run():
            try:
                result = task()
            except Cancelled:
                return
            except Exception as exc:
                self.dispatch.emit(lambda exc=exc: fail(exc))
            else:
                self.dispatch.emit(lambda: success(result))
        Thread(target=run, daemon=True).start()

    def source_name(self):
        return PROVIDERS[self.provider].name

    def load_json(self, key, default):
        try:
            value = json.loads(self.settings.value(key, "null"))
            return value if isinstance(value, type(default)) else default
        except (ValueError, TypeError):
            return default

    def save_board(self):
        self.board.refresh_extent()
        self.settings.setValue("board", json.dumps(list(map(asdict, self.board.canvas.scene.objects.values()))))

    def add_screen(self, screen):
        overlay = self.overlays[screen] = Overlay(screen, demo_capture=self.demo_capture)
        overlay.on_edit = lambda: self.ink_edited(overlay)
        self.apply_ink(overlay)

    def remove_screen(self, screen):
        overlay = self.overlays.pop(screen, None)
        if overlay:
            if self.anchor_overlay is overlay:
                self.anchor_overlay = None
            self.invalidate(overlay)
            overlay.hide()
            overlay.deleteLater()

    def apply_ink(self, canvas):
        canvas.ink_color, canvas.highlight_color = self.pen_color, self.highlight_color
        canvas.ink_width, canvas.highlight_width = self.pen_width, self.highlight_width
        canvas.ink_opacity, canvas.highlight_opacity = self.pen_opacity, self.highlight_opacity

    def ink_edited(self, overlay):
        self.anchor_overlay = overlay
        self.ink_foreground[overlay] = self.external
        if overlay in self.samples:
            self.ink_baseline[overlay] = self.samples[overlay]

    def set_tool(self, tool):
        for overlay in self.overlays.values():
            overlay.configure(tool)
        for key, widget in self.panel.tool_buttons.items():
            widget.setChecked(key == tool)
        self.panel.raise_()

    def current_overlay(self):
        if self.anchor_overlay:
            return self.anchor_overlay
        hwnd = windows.foreground() or self.external
        if hwnd:
            pixels = windows.monitor_pixels(hwnd)
            for overlay in self.overlays.values():
                if overlay.pixel_rect() == pixels:
                    return overlay
        screen = self.app.screenAt(self.panel.anchor+QPoint(30, 30)) or self.app.primaryScreen()
        return self.overlays[screen]

    def edit_overlay(self, method):
        overlay = self.current_overlay()
        getattr(overlay.scene, method)()
        if method == "clear":
            overlay.selection = None
        overlay.update()

    def open_board(self):
        self.board.present("whiteboard")

    def open_settings(self):
        def edit(installed):
            dialog = Settings(self, installed)
            if not dialog.exec():
                return
            selected = dialog.provider.currentData()
            model = dialog.gemini_model.currentText()
            if selected != self.provider or model != self.gemini_model:
                self.stop()
            self.provider, self.key = selected, dialog.saved_key
            self.gemini_model = model
            self.voice_id = dialog.voices.currentData()
            self.rate, self.volume = dialog.rate.value(), dialog.volume.value()
            self.language = dialog.ocr.text().strip()
            self.pen_width, self.highlight_width = dialog.pen_width.value(), dialog.highlight_width.value()
            self.pen_opacity = dialog.pen_opacity.value()
            self.highlight_opacity = dialog.highlight_opacity.value()
            self.pen_color, self.highlight_color = dialog.colors.values()
            for canvas in (*self.overlays.values(), self.board.canvas):
                self.apply_ink(canvas)
            for key, value in {
                "provider": self.provider, "voice": self.voice_id, "rate": self.rate, "volume": self.volume,
                "gemini_model": self.gemini_model,
                "ocr": self.language, "pen_width": self.pen_width, "highlight_width": self.highlight_width,
                "pen_opacity": self.pen_opacity, "highlight_opacity": self.highlight_opacity,
                "pen_color": self.pen_color, "highlight_color": self.highlight_color,
            }.items():
                self.settings.setValue(key, value)
            self.panel.source.setText(self.source_name())
        self.worker(speech.voices, edit, lambda _: edit([]))

    def listen(self):
        self.stop()
        self.prepare_context()
        self.panel.set_state("Starting mic…")
        self.released = Event()
        self.listen_job = job = Event()
        released = self.released

        def listening():
            self.dispatch.emit(lambda: self.panel.set_state("Listening") if self.listen_job is job else None)

        def done(text):
            if self.listen_job is job:
                self.listen_job = None
                if text:
                    self.panel.question.setText(text)
                    self.ask_typed()
                else:
                    self.panel.set_state("Idle")
                    self.panel.show_caption("No speech was recognised. Hold the button or type your question.")

        self.worker(lambda: speech.dictation(released, job, listening), done,
                    lambda exc: self.fail(exc) if self.listen_job is job else None)

    def release_mic(self):
        self.released.set()
        if self.listen_job:
            self.panel.set_state("Transcribing")

    def ask_typed(self):
        question = self.panel.question.text().strip()
        if question:
            self.panel.question.clear()
            self.ask(question)

    def stop(self):
        self.prepare_timer.stop()
        self.cancel.set()
        self.queued_question = ""
        if self.listen_job:
            self.listen_job.set()
        self.listen_job = None
        self.timeline.stop()
        self.turn_image = None
        self.board_origin = None
        self.board_aliases.clear()
        self.visual_notice = ""
        self.teaching_error = ""
        self.drawings_completed = 0
        self.execution = VisualExecution()
        self.repair_source = None
        self.clear_focus()
        self.frames.clear()
        self.panel.set_state("Idle")

    def fail(self, error):
        self.listen_job = None
        self.turn_image = None
        self.panel.set_state("Idle")
        log.warning("tutor operation_failed type=%s", type(error).__name__)
        detail = str(error) if isinstance(error, (ValueError, RuntimeError, OSError)) else "Invalid response or Windows operation."
        self.panel.show_caption(detail[:270])

    def context(self, overlay, question, size):
        width, height = size
        normal = lambda x, y: [round(1000*x/width, 2), round(1000*y/height, 2)]
        selection = overlay.selection
        if selection:
            a, b = selection
            selection = [*normal(min(a[0], b[0]), min(a[1], b[1])),
                         *normal(max(a[0], b[0]), max(a[1], b[1]))]
        student = []
        for obj in list(overlay.scene.objects.values())[-36:]:
            if obj.owner == "student" and overlay.visible(obj):
                step = max(1, len(obj.points)//45)
                student.append({"kind": obj.kind, "points": [normal(*p) for p in obj.points[::step]]})
        cursor = overlay.cursor
        point = overlay.mapFromGlobal(QCursor.pos())
        if cursor is None and overlay.rect().contains(point) and not self.panel.contains_global(QCursor.pos()):
            cursor = point.x(), point.y()
        board_keys = ("id", "kind", "rect", "rotation", "label", "ends", "owner")
        return {
            "question": question, "selection": selection,
            "history": [{"role": item["role"], "text": item["text"][:480]}
                        for item in self.history[-8:] if isinstance(item, dict)
                        and isinstance(item.get("text"), str) and "role" in item],
            "student_annotations": student, "cursor": normal(*cursor) if cursor else None,
            "recent_actions": self.completed[-20:],
            "whiteboard": [{key: getattr(o, key) if key != "label" else o.label[:160] for key in board_keys}
                           for o in self.board.canvas.scene.objects.values()],
            "overlay": [{key: getattr(o, key) for key in (*board_keys, "capture_id")}
                        for o in list(overlay.scene.objects.values())[-48:]
                        if o.owner == "teacher" and overlay.visible(o)],
        }

    def prepare_context(self):
        if (self.provider == "mock" or not self.key or self.prewarming or self.capture_pending
                or self.timeline.active):
            return
        overlay = self.current_overlay()
        if not overlay or any(widget.isVisible() and not getattr(widget, "excluded", False)
                              for widget in (self.panel, self.board, *self.overlays.values())):
            return
        metrics = overlay.screen_ref.name(), (overlay.width(), overlay.height()), overlay.pixel_rect()
        language, square = self.language, self.provider == "subq"
        selection = self.context(overlay, "", metrics[1])["selection"]
        self.prewarming = True

        def prepare_locally():
            raw = capture.grab(metrics[2])
            shot = capture.analyze(raw, *metrics, language=language)
            shots = [shot]
            region = self.selection_crop(selection)
            if region:
                shots.append(capture.analyze(raw, *metrics, crop=region, language=language,
                                             fingerprint=shot.fingerprint))
            for shot in shots:
                _ = shot.square_media if square else shot.aspect_media

        def done(_):
            self.prewarming = False

        self.worker(prepare_locally, done, done)

    @staticmethod
    def selection_crop(selection):
        if selection:
            try:
                region = bbox(selection)
                if (region[2]-region[0])*(region[3]-region[1]) < 650_000:
                    return region
            except ValueError:
                return None
        return None

    def ask(self, question):
        if self.capture_pending:
            self.stop()
            self.queued_question = question
            self.panel.set_state("Processing")
            return
        self.stop()
        foreground = windows.foreground()
        if foreground and foreground != self.external:
            for layer in self.overlays.values():
                self.invalidate(layer)
            self.external = foreground
        overlay = self.current_overlay()
        self.set_tool("")
        cancel = self.cancel = Event()
        if self.provider != "mock" and not self.key:
            log.warning("tutor request_skipped provider=%s reason=missing_key", self.provider)
            self.fail(ValueError(f"Add a {self.source_name()} API key in Settings or use the offline Mock provider."))
            self.panel.question.setText(question)
            return
        provider = make_provider(self.provider, self.key, self.gemini_model)
        turn_budget = TurnBudget()
        log.info("tutor request_started provider=%s", self.provider)
        self.submitted_at = monotonic()
        self.panel.set_state("Processing")
        self.panel.show_caption("")
        self.board.caption.clear()
        source_window = self.external
        size = overlay.width(), overlay.height()
        metrics = overlay.screen_ref.name(), size, overlay.pixel_rect()
        context = self.context(overlay, question, size)
        self.history.append({"role": "student", "text": question})
        self.persist_history()
        language = self.language
        # Hide unsupported windows instead of changing the opacity of Qt's layered HWND.
        hidden = []
        for widget in (self.panel, self.board, *self.overlays.values()):
            if not self.demo_capture and widget.isVisible() and not getattr(widget, "excluded", False):
                hidden.append(widget)
                widget.hide()
        if not overlay.excluded and not self.demo_capture:
            log.info("overlay capture using layered-window fallback")
        context["screen_marks_available"] = True
        if self.demo_capture or hidden:
            context["allow_screen_inspection"] = False
        self.capture_pending = True

        def restore():
            for widget in hidden:
                if widget in (self.panel, self.board, *self.overlays.values()):
                    attribute = Qt.WidgetAttribute.WA_ShowWithoutActivating
                    prior = widget.testAttribute(attribute)
                    widget.setAttribute(attribute, True)
                    widget.show()
                    widget.setAttribute(attribute, prior)
            self.capture_pending = False
            if self.queued_question:
                self.ask(self.queued_question)

        def source_ready(raw):
            restore()
            if cancel.is_set() or overlay not in self.overlays.values():
                return
            if (windows.foreground() or self.external) != source_window:
                self.fail(ValueError("The foreground window changed during capture. Ask again on the study screen."))
                return
            overlay.capture_epoch += 1
            self.samples[overlay] = capture.signature(raw)
            self_signature = self.samples[overlay]
            ink_source = self.ink_baseline.get(overlay)
            if ink_source is not None:
                if context["selection"] and capture.changed(ink_source, self_signature, context["selection"]):
                    context["selection"] = None
                clean_ink = []
                for item in context["student_annotations"]:
                    if not item["points"]:
                        continue
                    xs, ys = zip(*item["points"])
                    region = (max(0, min(xs)-4), max(0, min(ys)-4),
                              min(1000, max(xs)+4), min(1000, max(ys)+4))
                    if not capture.changed(ink_source, self_signature, region):
                        clean_ink.append(item)
                context["student_annotations"] = clean_ink
            self.turn_image = (overlay, self.samples[overlay], source_window, cancel)

            def teach():
                start = monotonic()
                original = capture.analyze(raw, *metrics, language=language, fingerprint=self_signature)
                log.info("capture ready width=%d height=%d ocr_available=%s ocr_entries=%d elapsed_ms=%d",
                         *original.size, original.ocr_status == "available", len(original.frame.ocr),
                         (monotonic()-start)*1000)
                self.dispatch.emit(lambda: self.set_ocr_status(original.ocr_status, cancel))

                def crop(region):
                    check_cancel(cancel)
                    if self.demo_capture or hidden:
                        raise ValueError("Fresh crops require Windows capture exclusion on this desktop")
                    latest = capture.grab(metrics[2])
                    if capture.changed(original.fingerprint, capture.signature(latest), region):
                        raise ValueError("The source changed. Ask again on the new screen.")
                    return capture.analyze(latest, *metrics, crop=region, language=language)

                if not isinstance(provider, Mock):
                    selected = None
                    region = self.selection_crop(context.get("selection"))
                    if region:
                        try:
                            selected = capture.analyze(raw, *metrics, crop=region, language=language,
                                                       fingerprint=self_signature)
                        except (ValueError, OSError):
                            pass

                    def ready_for_repair():
                        if self.cancel is cancel and not cancel.is_set():
                            self.repair_source = provider, original, overlay, source_window, metrics, language, turn_budget

                    self.dispatch.emit(ready_for_repair)
                    result = provider.teach(context, original, crop, cancel, on_segment=lambda segment, frames:
                        self.dispatch.emit(lambda: self.stream_segment(segment, frames, cancel)),
                        turn_budget=turn_budget, selected_image=selected)
                    issues = provider.last_issues
                    def plan_issues():
                        if self.cancel is cancel and not cancel.is_set():
                            self.execution.plan_issues += issues
                    self.dispatch.emit(plan_issues)
                    return result
                return provider.teach(context, original, crop, cancel)

            self.worker(teach, lambda result: self.plan_ready(result, cancel),
                        lambda exc: self.teaching_failed(exc, cancel))

        def failed(exc):
            restore()
            if not cancel.is_set():
                self.fail(exc)

        def start_capture():
            if self.demo_capture:
                try:
                    raw = self.grab_demo_screens({overlay: metrics[2]})[overlay]
                except OSError as exc:
                    failed(exc)
                else:
                    source_ready(raw)
            else:
                self.worker(lambda: capture.grab(metrics[2], include_layered=overlay.excluded),
                            source_ready, failed)

        QTimer.singleShot(50 if hidden else 0, start_capture)

    def set_ocr_status(self, status, cancel):
        if self.cancel is cancel and not cancel.is_set():
            self.ocr_status = status
            self.panel.source.setToolTip(status if status != "available" else "")

    def plan_ready(self, result, cancel):
        if cancel.is_set() or self.cancel is not cancel:
            return
        plan, self.frames, rejected = result
        actions = [action for segment in plan for action in segment.actions]
        log.info("teaching plan segments=%d captures=%d overlay_actions=%d board_actions=%d rejected_actions=%d",
                 len(plan), len(self.frames), sum(a.surface == "overlay" for a in actions),
                 sum(a.surface != "overlay" for a in actions), rejected)
        if rejected:
            log.info("teaching plan had rejected instructions; outstanding=%d", self.execution.plan_issues)
        self.panel.set_state("Teaching")
        if self.timeline.streaming:
            self.timeline.streaming = False
        else:
            for segment in plan:
                self.execution.expect(segment)
            self.timeline.start(plan)

    def stream_segment(self, segment, frames, cancel):
        if cancel.is_set() or self.cancel is not cancel:
            return
        self.frames = frames
        self.execution.expect(segment)
        if not self.timeline.streaming:
            self.panel.set_state("Teaching")
            self.timeline.start((), streaming=True)
        self.timeline.append(segment)

    def teaching_failed(self, error, cancel):
        if cancel.is_set() or self.cancel is not cancel:
            return
        if self.timeline.streaming:
            self.timeline.streaming = False
            self.teaching_error = str(error) if isinstance(error, ValueError) else "The rest of the lesson did not arrive."
            log.warning("teaching stream interrupted type=%s", type(error).__name__)
        else:
            self.fail(error)

    def play(self, text):
        return speech.speak(text, self.voice_id, self.rate, self.volume)

    def caption(self, text, warning):
        if self.submitted_at is not None:
            log.info("tutor first_visible_step elapsed_ms=%d", 1000*(monotonic()-self.submitted_at))
            self.submitted_at = None
        self.panel.show_caption(f"{text}\n{warning}" if warning else text)
        self.board.caption.setText(text)
        self.board.caption.show()

    def persist_history(self):
        self.history = self.history[-60:]
        self.settings.setValue("history", json.dumps(self.history, ensure_ascii=False))

    def record(self, text, complete):
        self.clear_focus()
        self.history.append({"role": "teacher", "text": text, "completed": complete})
        self.persist_history()

    def idle(self):
        self.execution.verify_scene()
        if self.repair_source and self.execution.missing() and self.repair_visuals():
            return
        self.panel.set_state("Idle")
        self.turn_image = None
        status = self.execution.status()
        log.info("visual execution status=%s planned=%d missing=%d plan_issues=%d",
                 status, len(self.execution.expected), len(self.execution.missing()), self.execution.plan_issues)
        visual_notice = self.execution.notice() if self.execution.expected or self.execution.plan_issues else self.visual_notice
        if status == "complete" and len(self.execution.expected) > 1:
            visual_notice = "All planned visual actions were placed."
        notice = "\n".join(filter(None, (visual_notice, self.teaching_error)))
        if notice:
            narration = self.panel.caption.text()
            self.panel.show_caption(f"{narration}\n{notice}" if narration else notice)

    def repair_visuals(self):
        provider, original, overlay, source_window, metrics, language, turn_budget = self.repair_source
        self.repair_source = None
        missing = self.execution.missing()
        cancel = self.cancel
        if not turn_budget.available(2) or cancel.is_set() or overlay not in self.overlays.values():
            return False
        screen_ok = ((windows.foreground() or self.external) == source_window and source_window
                     and all(not widget.isVisible() or getattr(widget, "excluded", False)
                             for widget in (self.panel, self.board, *self.overlays.values())))
        targets = [(action, result) for action, result in missing if action.surface != "overlay" or screen_ok]
        if not targets:
            return False
        screen_needed = any(action.surface == "overlay" for action, _ in targets)
        context = self.context(overlay, self.history[-1]["text"] if self.history else "",
                               (overlay.width(), overlay.height()))
        # Record only failed IDs and current scene contents. Old overlay coordinates are never reused.
        context["execution_repair"] = {
            "instruction": "Correct only the failed visual actions using the same IDs and tools. "
                           "Keep completed drawings. Locate screen targets anew in the fresh source. "
                           "If the target is gone, leave it unmarked. Speak only about the correction.",
            "failed": [{"tool": action.tool, "id": action.args.get("id"), "surface": action.surface,
                        "reason": result.reason} for action, result in targets[:8]],
        }
        context["screen_marks_available"] = bool(screen_needed)
        if screen_needed:
            self.turn_image = None
        context["question"] = next((item["text"] for item in reversed(self.history)
                                    if item["role"] == "student"), "")
        context.pop("overlay", None)
        context.pop("selection", None)
        context.pop("cursor", None)
        allowed = {VisualExecution.key(action) for action, _ in targets[:8]}
        self.panel.set_state("Processing")

        def work():
            check_cancel(cancel)
            fresh = original
            if screen_needed:
                raw = capture.grab(metrics[2])
                if (windows.foreground() or self.external) != source_window:
                    raise ValueError("The study window changed before Chalk could recover the annotation.")
                fresh = capture.analyze(raw, *metrics, language=language)

                def install_source():
                    if (self.cancel is cancel and not cancel.is_set()
                            and (windows.foreground() or self.external) == source_window):
                        overlay.capture_epoch += 1
                        self.samples[overlay] = fresh.fingerprint
                        self.turn_image = (overlay, fresh.fingerprint, source_window, cancel)

                self.dispatch.emit(install_source)

            def deliver(segment, frames):
                actions = tuple(action for action in segment.actions if VisualExecution.key(action) in allowed)
                if actions:
                    chosen = replace(segment, actions=actions, speech="Here is the visual correction.")
                    self.dispatch.emit(lambda: self.stream_segment(chosen, frames, cancel))

            return provider.teach(context, fresh, None, cancel, on_segment=deliver,
                                  turn_budget=turn_budget, execution=True)

        def done(_):
            if self.cancel is not cancel or cancel.is_set():
                return
            if self.timeline.active:
                self.timeline.streaming = False
            else:
                self.idle()

        self.worker(work, done, done)
        return True

    def clear_focus(self):
        for overlay in self.overlays.values():
            if overlay.focus:
                overlay.focus.clear()
                overlay.update()

    def skip_visual(self, action, reason, notice="Chalk couldn’t show a visual for this explanation."):
        log.warning("visual skipped tool=%s surface=%s reason=%s", action.tool, action.surface, reason)
        visual_trace("skipped", action, reason=reason)
        self.visual_notice = notice
        self.last_visual_failure = reason

    def visual_outcome(self, action, outcome):
        if outcome.reason in ("begin_failed", "deferred_begin_failed") and self.last_visual_failure:
            outcome = replace(outcome, reason=self.last_visual_failure)
        self.execution.report(action, outcome)
        if outcome.status == "failed":
            visual_trace("execution_failed", action, reason=outcome.reason)

    def precheck_visual(self, action):
        if action.surface != "overlay" or action.tool in ("set_surface", "write", "write_math", "write_code",
                                                           "connect", "animate", "erase", "transform"):
            return ""
        if not self.turn_image:
            return "source_unavailable"
        canvas, baseline, foreground, _ = self.turn_image
        frame = self.frames.get(action.args.get("capture_id"))
        if (not frame or canvas.pixel_rect() != frame.pixels or (canvas.width(), canvas.height()) != frame.logical_size
                or foreground != (windows.foreground() or self.external)):
            return "screen_changed"
        try:
            obj = prepare(action, canvas.scene.objects, self.frames)
            if capture.changed(baseline, self.samples.get(canvas, baseline), self.normal_bounds(canvas, obj)):
                return "target_changed"
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            return validation_reason(exc)
        return ""

    def blocked_overlay(self, action, reason, notice=None):
        if action.tool in ("write_code", "write", "write_math"):
            log.info("visual fallback tool=%s surface=whiteboard reason=%s", action.tool, reason)
            visual_trace("whiteboard_fallback", action, reason=reason)
            args = {"id": action.args.get("id"), "text": action.args.get("text"),
                    "bbox": [65, 55, 935, 225]}
            return self.begin_action(replace(action, surface="whiteboard", args=args))
        if notice:
            self.skip_visual(action, reason, notice)
        else:
            self.skip_visual(action, reason)
        return None

    def begin_action(self, action):
        self.last_visual_failure = ""
        overlay = action.surface == "overlay"
        try:
            if overlay and not self.turn_image:
                return self.blocked_overlay(action, "source_unavailable",
                                            "The source screen changed before Chalk could mark it.")
            canvas = self.turn_image[0] if overlay else self.board.canvas
            objects = canvas.scene.objects | {key: obj for key, (obj, _) in canvas.preview.items()}
            original_id = action.args.get("id")
            if not overlay and isinstance(original_id, str):
                args = dict(action.args)
                if action.tool in ("transform", "erase", "animate"):
                    args["id"] = self.board_aliases.get(original_id, original_id)
                elif original_id not in self.board_aliases and original_id in objects:
                    args["id"] = f"b{uuid4().hex}"
                else:
                    args["id"] = self.board_aliases.get(original_id, original_id)
                for key in ("from_id", "to_id"):
                    if isinstance(args.get(key), str):
                        args[key] = self.board_aliases.get(args[key], args[key])
                action = replace(action, args=args)
            if action.args.get("id") in canvas.preview:
                raise ValueError("Duplicate drawing identifier in the current segment")
            if action.tool == "connect" and any(
                    isinstance(action.args.get(key), str) and action.args[key] not in objects
                    for key in ("from_id", "to_id")):
                return DEFER_DRAWING
            obj = prepare(action, objects, self.frames, board_page=self.board_origin or 0)
            if obj is None:
                if not overlay:
                    self.board.present(action.surface, passive=True)
                    log.info("visual surface_opened surface=%s", action.surface)
                return None
            if overlay:
                _, baseline, foreground, _ = self.turn_image
                if (canvas.pixel_rect() != self.frames[obj.capture_id].pixels or
                        (canvas.width(), canvas.height()) != self.frames[obj.capture_id].logical_size or
                        foreground != (windows.foreground() or self.external)):
                    return self.blocked_overlay(action, "screen_changed",
                                                "The source screen changed before Chalk could mark it.")
                refs = obj.ends[::2] or ((obj.id,) if action.tool in ("erase", "transform", "animate") else ())
                if any(not canvas.visible(objects[key]) or capture.changed(
                        self.sources[objects[key].capture_id][1],
                        self.samples.get(canvas, baseline), self.normal_bounds(canvas, objects[key]))
                       for key in refs):
                    return self.blocked_overlay(action, "referenced_mark_changed")
                region = self.normal_bounds(canvas, obj)
                if capture.changed(baseline, self.samples.get(canvas, baseline), region):
                    return self.blocked_overlay(action, "target_changed",
                                                "The area changed before Chalk could mark it.")
                if obj.kind == "code":
                    _, text_height = text_layout(obj.label, "code", round(obj.rect[2])-24)
                    if obj.rect[2] < 180 or obj.rect[3] < text_height+20 or not capture.blank_region(baseline, region):
                        return self.blocked_overlay(action, "insufficient_blank_space")
                if obj.kind in ("text", "math") and not obj.note:
                    _, text_height = text_layout(obj.label, "handwritten" if obj.handwritten else obj.kind,
                                                 round(obj.rect[2])-24)
                    if obj.rect[2] < 48 or obj.rect[3] < text_height+20:
                        return self.blocked_overlay(action, "text_would_clip")
                self.sources[obj.capture_id] = (canvas, baseline, foreground)
                canvas.valid_captures.add(obj.capture_id)
                canvas.expired_marks.discard((obj.capture_id, obj.id))
                promoted = windows.raise_overlay(int(canvas.winId()))
                visual_trace("overlay_z_order", action, reason="raised" if promoted else "Win32 promotion failed")
                self.panel.raise_()
            else:
                obj = fit_board_text(obj)
                if self.board_origin is None and action.tool not in ("connect", "erase", "animate", "transform"):
                    height = BOARD_SIZE[1]
                    last = max((old.rect[1]+old.rect[3] for old in objects.values()), default=0)
                    page = max(0, ceil(last/height)-1)
                    rect = bounds(obj, objects).translated(0, page*height)
                    if last and (last-page*height >= height-65 or any(
                            not old.ends and rect.intersects(bounds(old, objects).adjusted(-6, -6, 6, 6))
                            for old in objects.values())):
                        page += 1
                    self.board_origin = page
                    if page:
                        obj = fit_board_text(prepare(action, objects, self.frames, board_page=page))
                self.board.present(action.surface, passive=True)
                if action.tool not in ("erase", "animate", "transform") and isinstance(original_id, str):
                    self.board_aliases[original_id] = obj.id
            handle = (canvas, obj, action.tool)
            visual_trace("render_started", action, rect=obj.rect)
            if action.tool != "erase":
                canvas.preview[obj.id] = (objects[obj.id], 1.) if action.tool == "transform" else (obj, 0.)
            if not overlay and action.tool != "erase":
                self.board.reveal(obj)
            canvas.update()
            return handle
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            label = validation_reason(exc)
            if overlay:
                return self.blocked_overlay(action, label)
            self.skip_visual(action, label)
            return None

    def update_action(self, handle, progress):
        canvas, obj, tool = handle
        if canvas in (self.board.canvas, *self.overlays.values()) and tool != "erase" and obj.id in canvas.preview:
            origin = canvas.scene.objects.get(obj.id)
            if tool == "transform" and origin:
                rect = tuple(a+(b-a)*progress for a, b in zip(origin.rect, obj.rect))
                rotation = origin.rotation + (obj.rotation-origin.rotation)*progress
                canvas.preview[obj.id] = (replace(obj, rect=rect, rotation=rotation), 1.)
            else:
                canvas.preview[obj.id] = (obj, progress)
            canvas.update()

    def finish_action(self, handle, commit):
        canvas, obj, tool = handle
        if canvas not in (self.board.canvas, *self.overlays.values()):
            return ExecutionOutcome("failed", "surface_removed")
        objects = canvas.scene.objects
        if commit and obj.ends and any(key not in objects and key in canvas.preview for key in obj.ends[::2]):
            # The wire may finish animating before its newly drawn components finish.
            self.update_action(handle, 1.)
            return False
        canvas.preview.pop(obj.id, None)
        still_present = tool not in ("transform", "erase", "animate") or obj.id in objects
        attached = not obj.ends or all(key in objects for key in obj.ends[::2])
        if commit and canvas.visible(obj) and still_present and attached:
            if tool == "erase":
                canvas.scene.remove(obj.id)
            elif obj.focus:
                canvas.focus[obj.id] = obj
            elif tool != "animate":
                canvas.scene.put(obj)
            self.completed.append({"tool": tool, "id": obj.id, "capture_id": obj.capture_id})
            del self.completed[:-24]
            if tool != "erase":
                self.drawings_completed += 1
            log.info("visual applied tool=%s surface=%s", tool, "overlay" if canvas.overlay else "whiteboard")
            visual_trace("committed", rect=obj.rect)
            if canvas is self.board.canvas:
                self.save_board()
            outcome = ExecutionOutcome("committed", evidence=(canvas, obj))
        elif commit:
            self.visual_notice = "The target changed before Chalk could finish drawing."
            log.warning("visual dropped tool=%s reason=target_changed", tool)
            visual_trace("dropped", reason="Target changed before commit", rect=obj.rect)
            outcome = ExecutionOutcome("failed", "target_or_dependency_changed")
        else:
            visual_trace("cancelled", rect=obj.rect)
            outcome = ExecutionOutcome("cancelled")
        canvas.update()
        return outcome

    def normal_bounds(self, canvas, obj):
        from PySide6.QtGui import QTransform

        objects = canvas.scene.objects | {key: value[0] for key, value in canvas.preview.items()}
        rect = bounds(obj, objects)
        if obj.rotation:
            center = rect.center()
            rect = QTransform().translate(center.x(), center.y()).rotate(obj.rotation).translate(
                -center.x(), -center.y()).mapRect(rect)
        points = [rect.topLeft(), rect.bottomRight()]
        if obj.kind == "arrow":
            from PySide6.QtCore import QPointF
            points.extend(QPointF(*point) for point in obj.points)
        xs = [1000*p.x()/canvas.width() for p in points]
        ys = [1000*p.y()/canvas.height() for p in points]
        return (max(0, min(xs)-6), max(0, min(ys)-6),
                min(1000, max(xs)+6), min(1000, max(ys)+6))

    def invalidate(self, overlay):
        overlay.capture_epoch += 1
        self.ink_foreground.pop(overlay, None)
        self.samples.pop(overlay, None)
        self.ink_baseline.pop(overlay, None)
        for key in tuple(overlay.valid_captures):
            self.sources.pop(key, None)
        overlay.valid_captures.clear()
        overlay.expired_marks.clear()
        overlay.invalidate_ink()
        if self.anchor_overlay is overlay:
            self.anchor_overlay = None
        if self.turn_image and self.turn_image[0] is overlay:
            self.turn_image = None

    def grab_demo_screens(self, rectangles):
        from mss.exception import ScreenShotError

        # Demo windows remain visible on the desktop. Exclude their pixels only
        # for Chalk's own capture, including the samples that check for staleness.
        excluded = []
        try:
            for widget in (self.panel, self.board, *self.overlays.values()):
                if not widget.isVisible() or getattr(widget, "excluded", False):
                    continue
                hwnd = int(widget.winId())
                if not windows.set_capture_affinity(hwnd, excluded=True):
                    raise OSError("Chalk couldn’t keep its demo windows out of the study capture.")
                excluded.append(hwnd)
            windows.flush_compositor()
            return {overlay: capture.grab(rect) for overlay, rect in rectangles.items()}
        except ScreenShotError as exc:
            raise OSError("Chalk couldn’t capture the study screen in demo mode.") from exc
        finally:
            for hwnd in excluded:
                if not windows.set_capture_affinity(hwnd, excluded=False):
                    log.warning("Could not restore screen capture for a demo window")

    def watch(self):
        foreground = windows.foreground()
        if self.demo_capture and windows.is_snipping_tool(foreground):
            return
        if foreground and self.external and foreground != self.external:
            for overlay in self.overlays.values():
                self.invalidate(overlay)
        if foreground:
            self.external = foreground
            cursor = QCursor.pos()
            if not self.panel.contains_global(cursor) and (
                    not self.board.isVisible() or not self.board.frameGeometry().contains(cursor)):
                screen = self.app.screenAt(cursor)
                if screen in self.overlays:
                    overlay = self.overlays[screen]
                    local = overlay.mapFromGlobal(cursor)
                    overlay.cursor = local.x(), local.y()
        if self.watching or self.capture_pending:
            return
        watched = set(self.ink_foreground) | {entry[0] for entry in self.sources.values()}
        if self.turn_image:
            watched.add(self.turn_image[0])
        drawing = {o for o in self.overlays.values() if o.tool}
        watched.update(drawing)
        requests = {o: (o.pixel_rect(), o.excluded, o.capture_epoch) for o in watched}
        if not requests:
            return
        self.watching = True

        def sampled(results):
            self.watching = False
            if self.demo_capture and windows.is_snipping_tool(windows.foreground()):
                return
            for overlay, sample in results.items():
                if overlay not in self.overlays.values() or requests[overlay][2] != overlay.capture_epoch:
                    continue
                self.samples[overlay] = sample
                if overlay in self.ink_foreground:
                    base = self.ink_baseline.setdefault(overlay, sample)
                    if capture.changed(base, sample):
                        overlay.invalidate_ink()
                        self.ink_foreground.pop(overlay, None)
                        self.ink_baseline.pop(overlay, None)
                        if self.anchor_overlay is overlay:
                            self.anchor_overlay = None
                marks = (list(overlay.scene.objects.values()) + list(overlay.focus.values())
                         + [obj for obj, _ in overlay.preview.values()])
                for key in tuple(overlay.valid_captures):
                    _, base, _ = self.sources[key]
                    active = [obj for obj in marks if obj.capture_id == key and overlay.visible(obj)]
                    expired = {(key, obj.id) for obj in active
                               if capture.changed(base, sample, self.normal_bounds(overlay, obj))}
                    if expired:
                        visual_trace("expired", reason="Underlying region changed")
                        overlay.expired_marks.update(expired)
                        overlay.update()
                    if not active or len(expired) == len(active):
                        overlay.valid_captures.discard(key)
                        self.sources.pop(key, None)

        if self.demo_capture:
            try:
                images = self.grab_demo_screens({overlay: value[0] for overlay, value in requests.items()})
            except OSError:
                self.watching = False
                log.warning("Demo visual verification capture failed")
            else:
                sampled({overlay: capture.signature(image) for overlay, image in images.items()})
            return

        self.worker(lambda: {o: capture.signature(capture.grab(rect, include_layered=False)
                                                 if not excluded else capture.grab(rect))
                             for o, (rect, excluded, _) in requests.items()},
                    sampled, lambda _: setattr(self, "watching", False))


class DiagnosticSheet(QWidget):
    """An ordinary capturable window with stable text, code and a small circuit."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Chalk diagnostic source")
        self.resize(960, 560)
        self.alternate = False
        layout = QVBoxLayout(self)
        layout.addStretch()
        layout.addWidget(button("Change source to test annotation expiry", self.flip))

    def flip(self):
        self.alternate = not self.alternate
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#f9f8f3" if not self.alternate else "#d9eaf1"))
        painter.setPen(QPen(QColor("#22323c"), 3))
        painter.setFont(QFont("Segoe UI", 23))
        painter.drawText(90, 125, "Screen grounding" if not self.alternate else "A different page")
        if not self.alternate:
            painter.setFont(QFont("Segoe UI", 17))
            painter.drawText(90, 192, "The capacitor stores electrical energy.")
            painter.setFont(QFont("Consolas", 15))
            painter.drawText(90, 252, "sample = values[len(values)]")
            for x, y, x1, y1 in ((420, 355, 528, 355), (528, 320, 528, 390),
                                 (552, 320, 552, 390), (552, 355, 655, 355)):
                painter.drawLine(x, y, x1, y1)
            painter.drawText(520, 420, "C1")
        painter.end()
