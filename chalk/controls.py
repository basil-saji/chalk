from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from . import windows


FLOAT_STYLE = """
QWidget#rail, QWidget#composer { background: #171d25; border: 1px solid #343d48; }
QWidget#rail { border-radius: 25px; }
QWidget#composer { border-radius: 18px; }
QWidget#composer QLabel { color: #ecf2f6; }
QWidget#composer QLabel#composerTitle { font-size: 11pt; font-weight: 600; }
QWidget#composer QLabel#composerMeta { color: #aab8c4; font-size: 9pt; }
QWidget#composer QLabel#lessonCaption { color: #dbe6ee; font-size: 10pt; }
QWidget#composer QLineEdit { background: #222a34; color: #f2f7fb; border: 1px solid #435061;
    border-radius: 9px; padding: 7px 9px; }
QWidget#composer QLineEdit:focus { border: 1px solid #8fe6c9; }
QFrame#railDivider { background: #36414c; border: none; min-height: 1px; max-height: 1px; }
"""


def glyph(p, name):
    """Paint on a 24-unit grid shared by the floating controls."""
    def line(*points):
        path = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(*point)
        p.drawPath(path)

    def box(x, y, w, h, radius=2):
        p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    if name == "erase":
        line((4.5, 15.5), (12.5, 6), (15, 5.5), (20, 10.5), (20, 12.4),
             (13.5, 20), (9, 20), (4.5, 15.5))
        line((8, 11), (16, 18))
        line((13.5, 20), (20, 20))
    elif name in ("chalk", "pen", "highlight"):
        p.save()
        p.translate(12, 12)
        p.rotate(42)
        if name in ("chalk", "highlight"):
            box(-3.2, -8.2, 6.4, 14.4, 1.4)
            line((-3.2, 2.7), (3.2, 2.7))
        else:
            line((-2.6, 5.4), (-2.6, -6.5), (-1.3, -8), (1.3, -8), (2.6, -6.5),
                 (2.6, 5.4), (0, 8.5), (-2.6, 5.4), (2.6, 5.4))
        p.restore()
        if name == "chalk":
            line((10.7, 21), (19.5, 21))
        elif name == "highlight":
            line((4.5, 20.5), (18.5, 20.5))
    elif name == "pointer":
        line((6, 3), (18, 13), (12.7, 13.5), (10, 18.8), (6, 3))
    elif name == "region":
        for x, y, dx, dy in ((4, 4, 1, 1), (20, 4, -1, 1), (4, 20, 1, -1), (20, 20, -1, -1)):
            line((x+4*dx, y), (x, y), (x, y+4*dy))
        box(9, 9, 6, 6, 1)
    elif name == "ask":
        box(3.5, 4.5, 17, 13, 3.5)
        line((8, 17.5), (6, 21), (12, 17.5))
        line((8, 9.7), (16, 9.7))
        line((8, 13), (13, 13))
    elif name == "board":
        box(3, 4.5, 18, 13, 2)
        line((9, 21), (12, 17.5), (15, 21))
        line((7, 13), (11, 9), (14, 12), (17, 8))
    elif name in ("undo", "redo"):
        p.save()
        if name == "redo":
            p.translate(24, 0)
            p.scale(-1, 1)
        line((9, 5), (4, 10), (9, 15))
        path = QPainterPath(QPointF(4, 10))
        path.cubicTo(14, 10, 19, 8, 19, 17)
        p.drawPath(path)
        p.restore()
    elif name == "clear":
        line((4, 6.5), (20, 6.5))
        line((8.5, 6.5), (8.5, 4), (15.5, 4), (15.5, 6.5))
        line((6.5, 7), (7.7, 20), (16.3, 20), (17.5, 7))
        line((10.5, 10), (10.5, 16.5))
        line((13.5, 10), (13.5, 16.5))
    elif name == "settings":
        for y, x in ((6, 9), (12, 15), (18, 10)):
            line((4, y), (x-2.3, y))
            p.drawEllipse(QPointF(x, y), 2.2, 2.2)
            line((x+2.3, y), (20, y))
    elif name == "mic":
        box(8.7, 3, 6.6, 11, 3.3)
        path = QPainterPath(QPointF(5.8, 10.7))
        path.cubicTo(5.8, 20, 18.2, 20, 18.2, 10.7)
        p.drawPath(path)
        line((12, 17.8), (12, 21), (8.8, 21))
        line((12, 21), (15.2, 21))
    elif name == "send":
        line((12, 19), (12, 5), (6.5, 10.5))
        line((12, 5), (17.5, 10.5))
    elif name == "stop":
        box(7, 7, 10, 10, 1.8)
    elif name == "close":
        line((6, 6), (18, 18))
        line((18, 6), (6, 18))


class IconButton(QPushButton):
    def __init__(self, icon, label, size=(34, 32), appearance="tool", icon_size=21):
        super().__init__()
        self.icon = icon
        self.appearance = appearance
        self.icon_size = icon_size
        self.activity = ""
        self.setFixedSize(*size)
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        round_button = self.appearance in ("fab", "mic", "stop")
        radius = min(rect.width(), rect.height())/2 if round_button else 9
        background, ink, outline = "transparent", "#bcc9d3", "#00000000"
        if self.appearance == "fab":
            background, ink, outline = "#172a28", "#b1f6de", "#527a70"
        elif self.appearance == "mic":
            background, ink, outline = "#222c37", "#e9f5ff", "#526171"
        elif self.appearance == "stop":
            background, ink, outline = "#422733", "#ffccd0", "#a66a75"
        elif self.appearance == "send":
            background, ink = "#a6eed6", "#16382f"
        if self.isChecked():
            background, ink, outline = "#284c45", "#b6fae3", "#497c70"
        elif self.underMouse() or self.isDown():
            if self.appearance == "send":
                background = "#cbfae9"
            elif self.appearance == "stop":
                background = "#633742"
            else:
                background, ink = "#334551", "#f4f9ff"
        if self.activity:
            outline = self.activity
        if self.hasFocus():
            outline = "#b1e5fb"
        painter.setBrush(QColor(background))
        painter.setPen(QPen(QColor(outline), 1.7 if self.activity else 1))
        painter.drawRoundedRect(rect, radius, radius)
        side = self.icon_size
        painter.translate((self.width()-side)/2, (self.height()-side)/2)
        painter.scale(side/24, side/24)
        painter.setPen(QPen(QColor(ink), 1.65, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        glyph(painter, self.icon)
        painter.end()


class Fab(IconButton):
    def hitButton(self, position):
        center = self.rect().center()
        delta = position-center
        return delta.x()**2+delta.y()**2 <= (self.width()/2)**2

    def mousePressEvent(self, event):
        self.origin = event.globalPosition().toPoint()
        self.dragged = False
        self.fab_origin = QPoint(self.window().anchor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint()-self.origin
            if delta.manhattanLength() >= QApplication.startDragDistance():
                self.dragged = True
            if self.dragged:
                self.window().place_fab(self.fab_origin+delta)

    def mouseReleaseEvent(self, event):
        if self.dragged:
            self.setDown(False)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class Panel(QWidget):
    def __init__(self, owner, diagnostic, flags, *, demo_capture=False):
        super().__init__(None, flags | Qt.WindowType.FramelessWindowHint)
        self.demo_capture = demo_capture
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Chalk")
        self.anchor = QPoint()
        self.expanded = diagnostic
        self.composer_open = diagnostic
        self.fab = Fab("chalk", "Chalk tools", (60, 60), "fab", 29)
        self.fab.setParent(self)
        self.fab.setToolTip("Open Chalk tools • drag to move")
        self.fab.clicked.connect(self.toggle)
        self.rail = QWidget(self)
        self.rail.setObjectName("rail")
        self.rail.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.rail.setFixedWidth(54)
        tools = QVBoxLayout(self.rail)
        tools.setContentsMargins(5, 9, 5, 9)
        tools.setSpacing(2)

        self.ask_button = self.add_tool(tools, "ask", "Ask Chalk", self.toggle_composer, True)
        self.add_tool(tools, "board", "Open whiteboard", owner.open_board)
        self.divider(tools)
        self.tool_buttons = {}
        for key, icon, label in (("", "pointer", "Pointer"), ("pen", "pen", "Pen"),
                                 ("highlight", "highlight", "Highlighter"),
                                 ("region", "region", "Select region"), ("erase", "erase", "Eraser")):
            self.tool_buttons[key] = self.add_tool(
                tools, icon, label, lambda checked, key=key: owner.set_tool(key if checked else ""), True)
        self.tool_buttons[""].setChecked(True)
        self.divider(tools)
        history = QHBoxLayout()
        history.setSpacing(0)
        for key in ("undo", "redo"):
            tool = IconButton(key, key.title(), (21, 27), icon_size=17)
            tool.clicked.connect(lambda _, key=key: owner.edit_overlay(key))
            history.addWidget(tool)
        tools.addLayout(history)
        self.add_tool(tools, "clear", "Clear annotations", lambda: owner.edit_overlay("clear"))
        self.add_tool(tools, "settings", "Settings", owner.open_settings)
        self.rail.adjustSize()

        self.mic = IconButton("mic", "Hold to talk", (48, 48), "mic", 25)
        self.mic.setParent(self)
        self.mic.pressed.connect(owner.listen)
        self.mic.released.connect(owner.release_mic)
        self.stop_button = IconButton("stop", "Stop explanation", (42, 42), "stop")
        self.stop_button.setParent(self)
        self.stop_button.clicked.connect(owner.stop)
        self.stop_button.hide()

        self.composer = QWidget(self)
        self.composer.setObjectName("composer")
        self.composer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.composer.setFixedWidth(322)
        content = QVBoxLayout(self.composer)
        content.setContentsMargins(14, 11, 14, 13)
        content.setSpacing(8)
        heading = QHBoxLayout()
        title = QLabel("Ask Chalk")
        title.setObjectName("composerTitle")
        heading.addWidget(title)
        heading.addStretch(1)
        self.state = QLabel("Idle")
        self.state.setObjectName("composerMeta")
        heading.addWidget(self.state)
        close = IconButton("close", "Close question panel", (25, 25), icon_size=16)
        close.clicked.connect(self.toggle_composer)
        heading.addWidget(close)
        content.addLayout(heading)

        entry = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setAccessibleName("Question")
        self.question.setPlaceholderText("Ask about this screen")
        self.question.setMaxLength(2000)
        self.question.returnPressed.connect(owner.ask_typed)
        entry.addWidget(self.question, 1)
        submit = IconButton("send", "Send question", (34, 34), "send")
        submit.clicked.connect(owner.ask_typed)
        entry.addWidget(submit)
        content.addLayout(entry)
        self.source = QLabel()
        self.source.setObjectName("composerMeta")
        content.addWidget(self.source)
        self.caption = QLabel()
        self.caption.setObjectName("lessonCaption")
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        content.addWidget(self.caption)
        self.caption.hide()

    def add_tool(self, layout, icon, label, slot, checkable=False):
        tool = IconButton(icon, label)
        tool.setCheckable(checkable)
        tool.clicked.connect(slot)
        layout.addWidget(tool, 0, Qt.AlignmentFlag.AlignHCenter)
        return tool

    def divider(self, layout):
        rule = QFrame()
        rule.setObjectName("railDivider")
        rule.setFixedWidth(26)
        layout.addWidget(rule, 0, Qt.AlignmentFlag.AlignHCenter)

    def toggle(self):
        self.expanded = not self.expanded
        self.reflow()

    def toggle_composer(self):
        self.composer_open = not self.composer_open
        self.reflow()
        if self.composer_open:
            self.activateWindow()
            self.question.setFocus(Qt.FocusReason.OtherFocusReason)

    def place_fab(self, position):
        self.anchor = position
        self.reflow()

    def reflow(self):
        side = self.fab.width()
        area = (QGuiApplication.screenAt(self.anchor+QPoint(side//2, side//2)) or
                QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()).availableGeometry()
        x = max(area.left(), min(area.right()-side+1, self.anchor.x()))
        y = max(area.top(), min(area.bottom()-side+1, self.anchor.y()))
        self.anchor = QPoint(x, y)
        inner_left = x+side//2 >= area.center().x()
        self.composer.adjustSize()
        self.rail.adjustSize()
        placements = {self.fab: QRect(x, y, side, side)}
        edge = x if inner_left else x+side

        def beside(widget, gap):
            return edge-gap-widget.width() if inner_left else edge+gap

        if self.expanded:
            rail_h = self.rail.height()
            rail_x = x+(side-self.rail.width())//2
            if y-area.top() >= rail_h+7:
                rail_y = y-7-rail_h
            elif area.bottom()-y-side >= rail_h+7:
                rail_y = y+side+7
            else:
                rail_y = max(area.top(), min(area.bottom()-rail_h+1, y-rail_h//2))
                rail_x = beside(self.rail, 66)
            placements[self.rail] = QRect(rail_x, rail_y, self.rail.width(), rail_h)
            placements[self.mic] = QRect(beside(self.mic, 9), y+6, self.mic.width(), self.mic.height())
            if self.composer_open:
                width = min(322, max(160, area.width()-side-140))
                self.composer.setFixedWidth(width)
                self.composer.adjustSize()
                card_x = beside(self.composer, 133 if rail_x != x+(side-self.rail.width())//2 else 14)
                card_x = max(area.left(), min(area.right()-width+1, card_x))
                card_y = max(area.top(), min(area.bottom()-self.composer.height()+1,
                                             y-8-self.composer.height()))
                placements[self.composer] = QRect(card_x, card_y, width, self.composer.height())
        if self.state.text() != "Idle":
            placements[self.stop_button] = QRect(beside(self.stop_button, 66 if self.expanded else 9),
                                                 y+9, self.stop_button.width(), self.stop_button.height())

        envelope = QRect(placements[self.fab])
        for rect in placements.values():
            envelope = envelope.united(rect)
        for widget in (self.rail, self.composer, self.mic, self.stop_button, self.fab):
            if widget in placements:
                widget.setGeometry(placements[widget].translated(-envelope.topLeft()))
                widget.show()
            else:
                widget.hide()
        self.ask_button.setChecked(self.composer_open)
        self.setFixedSize(envelope.size())
        self.move(envelope.topLeft())

    def contains_global(self, position):
        local = self.mapFromGlobal(position)
        return any(widget.isVisible() and widget.geometry().contains(local)
                   for widget in (self.fab, self.rail, self.composer, self.mic, self.stop_button))

    def show_caption(self, text):
        self.caption.setText(text)
        self.caption.setVisible(bool(text))
        if text and self.expanded:
            self.composer_open = True
        self.reflow()

    def set_state(self, state):
        self.state.setText(state)
        colors = {"Listening": "#54dff6", "Teaching": "#a6eed6", "Processing": "#ffc981",
                  "Starting mic…": "#54dff6", "Transcribing": "#ffc981"}
        self.fab.activity = colors.get(state, "")
        self.mic.activity = colors.get(state, "") if state in ("Listening", "Starting mic…") else ""
        self.fab.setToolTip(f"{state} • open Chalk tools" if state != "Idle" else "Open Chalk tools • drag to move")
        self.fab.update()
        self.mic.update()
        self.reflow()

    def showEvent(self, event):
        super().showEvent(event)
        self.excluded = windows.exclude(int(self.winId()), enabled=not self.demo_capture)
