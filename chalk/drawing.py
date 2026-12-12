from dataclasses import replace
from functools import lru_cache
from math import atan2, ceil, cos, hypot, sin
from uuid import uuid4

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF, QTextLayout, QTextOption
from PySide6.QtWidgets import QWidget

from .model import BOARD_SIZE, COLORS, TERMINALS, Object, Scene, endpoints, wire_polyline


TEXT_KINDS = frozenset(("text", "math", "code"))


@lru_cache(maxsize=48)
def drawing_font(kind):
    font = QFont({"code": "Consolas", "math": "Cambria Math", "handwritten": "Segoe Print"}.get(kind, "Segoe UI"))
    font.setPixelSize(19 if kind == "code" else 22)
    return font


@lru_cache(maxsize=48)
def text_layout(text, kind, width):
    font = drawing_font(kind)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    option.setFlags(QTextOption.Flag.IncludeTrailingSpaces)
    height = 0.
    paragraphs = []
    for paragraph in text.split("\n"):
        layout = QTextLayout(paragraph or " ", font)
        layout.setTextOption(option)
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height() + 2
        layout.endLayout()
        paragraphs.append(layout)
    return tuple(paragraphs), height


def fit_board_text(obj):
    if obj.kind not in TEXT_KINDS or obj.capture_id:
        return obj
    x, y, width, height = obj.rect
    style = "handwritten" if obj.handwritten else obj.kind
    metrics = QFontMetricsF(drawing_font(style))
    natural = ceil(max(map(metrics.horizontalAdvance, obj.label.split("\n"))))+24
    width = min(BOARD_SIZE[0]-12, max(width, min(760 if obj.kind == "code" else 180, natural)))
    x = min(x, BOARD_SIZE[0]-width-12)
    _, needed = text_layout(obj.label, style, round(width)-24)
    return replace(obj, rect=(x, y, width, max(height, needed+20)))


def path_for(obj, scene):
    x, y, w, h = obj.rect
    path = QPainterPath()

    def poly(*points):
        if not points:
            return
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)

    def line(*points):
        poly(*((x+u*w, y+v*h) for u, v in points))

    def arrow(start, end):
        a, b = end
        angle = atan2(b-start[1], a-start[0])
        size = min(17, max(5, hypot(a-start[0], b-start[1])*.23))
        poly((a-size*cos(angle-.5), b-size*sin(angle-.5)), end,
             (a-size*cos(angle+.5), b-size*sin(angle+.5)))

    kind = obj.kind
    if obj.ends:
        start, end = endpoints(obj, scene)
        if kind == "transition":
            if obj.ends[0] == obj.ends[2]:
                width = scene[obj.ends[0]].rect[2]
                rise = max(32, width*.65)
                path.moveTo(*start)
                control = end[0]+width*.65, end[1]-rise
                path.cubicTo(start[0]-width*.65, start[1]-rise, *control, *end)
                arrow(control, end)
            elif start != end:
                reverse = any(other.kind == "transition" and other.ends[::2] == obj.ends[::2][::-1]
                              for other in scene.values())
                if reverse:
                    dx, dy = end[0]-start[0], end[1]-start[1]
                    length = hypot(dx, dy)
                    offset = min(72, max(28, length*.21))
                    middle = (start[0]+dx/2-dy*offset/length, start[1]+dy/2+dx*offset/length)
                    path.moveTo(*start)
                    path.quadTo(*middle, *end)
                    arrow(middle, end)
                else:
                    points = wire_polyline(obj, scene)
                    poly(*points)
                    arrow(next(p for p in reversed(points[:-1]) if p != end), end)
        else:
            poly(*wire_polyline(obj, scene))
    elif kind == "arrow" and obj.capture_id and obj.points:
        poly(*obj.points)
        arrow(*obj.points[-2:])
    elif kind in ("line", "dashed_line", "arrow", "double_arrow"):
        dx, dy = obj.line_direction
        start = (x if dx > 0 else x+w, y if dy > 0 else y+h)
        end = (x+w if dx > 0 else x, y+h if dy > 0 else y)
        poly(start, end)
        if kind.endswith("arrow"):
            arrow(start, end)
        if kind == "double_arrow":
            arrow(end, start)
    elif kind in ("circle", "ellipse", "spotlight", "fsm_state"):
        pad = 4 if obj.capture_id and kind == "circle" else 0
        path.addEllipse(QRectF(x-pad, y-pad, w+2*pad, h+2*pad))
    elif kind in ("rectangle", "flow_node", "flip_flop", "draw_table") or kind.endswith("_flip_flop"):
        rect = QRectF(x, y, w, h)
        if kind == "flow_node":
            path.addRoundedRect(rect, 10, 10)
        else:
            path.addRect(rect)
        if kind == "draw_table":
            for col in range(1, len(obj.cells[0])):
                u = col/len(obj.cells[0])
                line((u, 0), (u, 1))
            for row in range(1, len(obj.cells)):
                v = row/len(obj.cells)
                line((0, v), (1, v))
        elif kind.endswith("flip_flop"):
            for name, (u, v) in TERMINALS[kind].items():
                if name == "clk":
                    line((0, v-.07), (.12, v), (0, v+.07))
                else:
                    line((u, v), (.13 if u == 0 else .87, v))
    elif kind == "triangle":
        line((.5, 0), (1, 1), (0, 1), (.5, 0))
    elif kind == "bracket":
        line((.65, 0), (.2, 0), (.2, 1), (.65, 1))
    elif kind == "underline":
        for left, _, right, bottom in obj.areas or ((x, y, x+w, y+h),):
            poly((left, bottom+3), (right, bottom+3))
    elif kind == "pointer":
        start, end = (x-22, y+h+18), (x, y+h*.55)
        poly(start, end)
        arrow(start, end)
    elif kind == "cross_out":
        line((0, 0), (1, 1))
        line((0, 1), (1, 0))
    elif kind == "student_path" or kind == "student_highlight":
        poly(*obj.points)
        if len(obj.points) == 1:
            path.addEllipse(QPointF(*obj.points[0]), obj.width/3, obj.width/3)
    elif kind in ("draw_path", "curve", "polygon", "draw_waveform", "plot_graph"):
        points = [(u/1000, v/1000) for u, v in obj.points]
        if kind == "curve":
            pairs = [(x+u*w, y+v*h) for u, v in points]
            path.moveTo(*pairs[0])
            for a, b in zip(pairs, pairs[1:]):
                path.quadTo(QPointF(*a), QPointF((a[0]+b[0])/2, (a[1]+b[1])/2))
            path.lineTo(*pairs[-1])
        elif kind == "draw_waveform":
            stepped = [points[0]]
            for v, p in points[1:]:
                stepped.extend(((v, stepped[-1][1]), (v, p)))
            line(*stepped)
        else:
            line(*(points + points[:1] if kind == "polygon" else points))
    elif kind == "resistor":
        line((0, .5), (.18, .5), (.24, .2), (.34, .8), (.44, .2),
             (.54, .8), (.64, .2), (.74, .8), (.82, .5), (1, .5))
    elif kind == "capacitor":
        line((0, .5), (.43, .5), (.43, .14), (.43, .86))
        line((.57, .14), (.57, .86))
        line((.57, .5), (1, .5))
    elif kind == "inductor":
        path.moveTo(x, y+h/2)
        path.lineTo(x+w*.12, y+h/2)
        for i in range(4):
            start = x+w*(.12+i*.19)
            path.cubicTo(start, y-h*.05, start+w*.19, y-h*.05, start+w*.19, y+h/2)
        path.lineTo(x+w, y+h/2)
    elif kind == "voltage_source":
        line((0, .5), (.27, .5))
        path.addEllipse(QRectF(x+w*.27, y, w*.46, h))
        line((.73, .5), (1, .5))
        line((.38, .5), (.46, .5))
        line((.42, .36), (.42, .64))
        line((.54, .5), (.62, .5))
    elif kind == "ground":
        line((.5, 0), (.5, .42))
        for a, b, v in ((.12, .88, .42), (.25, .75, .62), (.38, .62, .82)):
            line((a, v), (b, v))
    elif kind in ("and", "nand", "or", "nor", "xor", "xnor", "not", "buffer"):
        curved = kind in ("or", "nor", "xor", "xnor")
        bubble = .12 if kind in ("nand", "nor", "xnor", "not") else 0
        if kind in ("not", "buffer"):
            line((0, .5), (.2, .5))
            line((.2, .1), (.2, .9), (.72, .5), (.2, .1))
        else:
            for v in (.32, .68):
                line((0, v), (.31 if curved else .2, v))
            path.moveTo(x+w*.2, y+h*.1)
            if curved:
                path.cubicTo(x+w*.45, y+h*.06, x+w*.68, y+h*.2, x+w*.72, y+h*.5)
                path.cubicTo(x+w*.68, y+h*.8, x+w*.45, y+h*.94, x+w*.2, y+h*.9)
                path.quadTo(x+w*.43, y+h*.5, x+w*.2, y+h*.1)
                if kind in ("xor", "xnor"):
                    path.moveTo(x+w*.14, y+h*.1)
                    path.quadTo(x+w*.37, y+h*.5, x+w*.14, y+h*.9)
            else:
                path.lineTo(x+w*.46, y+h*.1)
                path.cubicTo(x+w*.8, y+h*.1, x+w*.8, y+h*.9, x+w*.46, y+h*.9)
                path.lineTo(x+w*.2, y+h*.9)
                path.closeSubpath()
        if bubble:
            start = .715 if kind == "nand" else .72
            path.addEllipse(QRectF(x+w*start, y+h*.39, w*bubble, h*.22))
            line((start+bubble, .5), (1, .5))
        else:
            start = .72 if curved else .715
            line((start, .5), (1, .5))
    elif kind in ("axes", "number_line", "wire"):
        v = .88 if kind == "axes" else .5
        u = .09 if kind == "axes" else 0
        line((u, v), (1, v))
        if kind != "wire":
            arrow((x+u*w, y+v*h), (x+w, y+v*h))
            for i in range(1, 10):
                tick = u+(1-u)*i/10
                poly((x+tick*w, y+v*h-4), (x+tick*w, y+v*h+4))
        if kind == "axes":
            line((u, v), (u, 0))
            arrow((x+u*w, y+v*h), (x+u*w, y))
    return path


def draw_partial(painter, path, progress):
    if progress >= 1:
        painter.drawPath(path)
        return
    parts = [list(part) for part in path.toSubpathPolygons()]
    total = sum(hypot(b.x()-a.x(), b.y()-a.y()) for part in parts for a, b in zip(part, part[1:]))
    remaining = total*progress
    for part in parts:
        trace = [part[0]] if len(part) else []
        for a, b in zip(part, part[1:]):
            length = hypot(b.x()-a.x(), b.y()-a.y())
            if length > remaining:
                trace.append(a+(b-a)*(remaining/length))
                painter.drawPolyline(QPolygonF(trace))
                return
            trace.append(b)
            remaining -= length
        if trace:
            painter.drawPolyline(QPolygonF(trace))


def render(painter, obj, scene, progress=1):
    if obj.ends and any(key not in scene for key in obj.ends[::2]):
        return
    x, y, w, h = obj.rect
    painter.save()
    painter.setOpacity(obj.opacity)
    if obj.rotation:
        painter.translate(x+w/2, y+h/2)
        painter.rotate(obj.rotation)
        painter.translate(-x-w/2, -y-h/2)
    color = QColor(obj.color)
    pen = QPen(color, obj.width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
               Qt.PenJoinStyle.RoundJoin)
    if obj.kind in ("dashed_line", "spotlight"):
        pen.setStyle(Qt.PenStyle.DashLine)
    painter.setPen(pen)
    if obj.kind == "highlight":
        areas = obj.areas or ((x, y, x+w, y+h),)
        for i, (left, top, right, bottom) in enumerate(areas):
            length = min(1, max(0, progress*len(areas)-i))
            painter.fillRect(QRectF(left, top, (right-left)*length, bottom-top), color)
    elif obj.kind in TEXT_KINDS:
        screen_note = obj.note
        width = 260 if screen_note else w
        height = 92 if screen_note else h
        if screen_note:
            clip = painter.clipBoundingRect()
            x = x+w+7 if x+w+width+7 <= clip.right() else max(0, x-width-7)
            y = min(y, max(0, clip.bottom()-height))
        paragraphs, needed = text_layout(obj.label, "handwritten" if obj.handwritten else obj.kind,
                                         round(width)-24)
        reveal = min(height, needed+20) * progress
        painter.setClipRect(QRectF(x, y, width, reveal), Qt.ClipOperation.IntersectClip)
        if obj.kind == "code" or screen_note:
            painter.fillRect(QRectF(x, y, width, height), QColor("#edf4f5"))
        origin = QPointF(x+12, y+9)
        for layout in paragraphs:
            layout.draw(painter, origin)
    else:
        draw_partial(painter, path_for(obj, scene), progress)
        if obj.kind == "draw_table" and progress >= .85:
            cell_w, cell_h = w/len(obj.cells[0]), h/len(obj.cells)
            font = QFont("Segoe UI")
            font.setPixelSize(int(max(8, min(18, cell_h*.42))))
            painter.setFont(font)
            for j, row in enumerate(obj.cells):
                for i, cell in enumerate(row):
                    rect = QRectF(x+i*cell_w, y+j*cell_h, cell_w, cell_h)
                    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                                     QFontMetricsF(font).elidedText(cell, Qt.TextElideMode.ElideRight, int(cell_w-5)))
        elif obj.kind.endswith("flip_flop") and progress >= .7:
            font = QFont("Segoe UI")
            font.setPixelSize(max(8, int(min(16, h*.16, w*.15))))
            painter.setFont(font)
            for name, (u, v) in TERMINALS[obj.kind].items():
                if name != "clk":
                    painter.drawText(QRectF(x+w*(.16 if u == 0 else .61), y+h*v-h*.14, w*.24, h*.28),
                                     Qt.AlignmentFlag.AlignCenter, {"nq": "Q̅"}.get(name, name.upper()))
            kind = obj.kind.removesuffix("_flip_flop").upper()
            painter.drawText(QRectF(x+w*.38, y, w*.24, h), Qt.AlignmentFlag.AlignCenter,
                             kind if obj.kind != "flip_flop" else "FF")
            if obj.label and obj.label != kind:
                painter.drawText(QRectF(x, y-23, w, 21), Qt.AlignmentFlag.AlignCenter, obj.label)
        elif obj.label and progress >= .7 and obj.ends:
            font = QFont("Segoe UI")
            font.setPixelSize(14)
            painter.setFont(font)
            middle = path_for(obj, scene).pointAtPercent(.5)
            painter.drawText(QRectF(middle.x()-55, middle.y()-22, 110, 20),
                             Qt.AlignmentFlag.AlignCenter, obj.label)
        elif obj.label and progress >= .7:
            font = QFont("Segoe UI")
            font.setPixelSize(18)
            painter.setFont(font)
            inside = obj.kind in ("flow_node", "fsm_state")
            painter.drawText(QRectF(x, y if inside else y-27, w, h if inside else 24),
                             Qt.AlignmentFlag.AlignCenter, obj.label)
    painter.restore()


def bounds(obj, objects):
    if obj.ends:
        path = path_for(obj, objects)
        return path.boundingRect()
    return QRectF(*obj.rect)


def hit(obj, point, objects):
    if obj.kind in TEXT_KINDS or obj.kind == "highlight":
        return bounds(obj, objects).adjusted(-7, -7, 7, 7).contains(point)
    from PySide6.QtGui import QPainterPathStroker, QTransform

    path = path_for(obj, objects)
    if obj.rotation:
        center = bounds(obj, objects).center()
        transform = QTransform().translate(center.x(), center.y()).rotate(obj.rotation)
        path = transform.translate(-center.x(), -center.y()).map(path)
    stroker = QPainterPathStroker()
    stroker.setWidth(max(16, obj.width+10))
    return stroker.createStroke(path).contains(point) or path.contains(point)


class Canvas(QWidget):
    def __init__(self, overlay=False, parent=None):
        super().__init__(parent)
        self.overlay = overlay
        self.scene = Scene()
        self.tool = "pen" if not overlay else ""
        self.preview = {}
        self.focus = {}
        self.selection = None
        self.student_epoch = "e"+uuid4().hex
        self.valid_captures = set()
        self.expired_marks = set()
        self.capture_epoch = 0
        self.ink_color = COLORS["blue"]
        self.ink_width = 3
        self.ink_opacity = 1
        self.highlight_color = COLORS["yellow"]
        self.highlight_width = 15
        self.highlight_opacity = .38
        self.on_edit = lambda: None
        self.drag = []
        self.moving = None
        self.cursor = None
        self.logical_height = BOARD_SIZE[1]
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TabletTracking)

    def viewport(self):
        if self.overlay:
            return 0., 0., 1.
        scale = max(.001, self.width()/BOARD_SIZE[0])
        return 0., 0., scale

    def logical(self, pos):
        x, y, scale = self.viewport()
        w, h = (self.width(), self.height()) if self.overlay else (BOARD_SIZE[0], self.logical_height)
        return min(w, max(0, (pos.x()-x)/scale)), min(h, max(0, (pos.y()-y)/scale))

    def visible(self, obj):
        if not self.overlay:
            return True
        return obj.capture_id == self.student_epoch or (
            obj.capture_id in self.valid_captures and (obj.capture_id, obj.id) not in self.expired_marks)

    def invalidate_ink(self):
        self.student_epoch = "e"+uuid4().hex
        self.selection = None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.overlay:
            if self.tool:
                painter.fillRect(self.rect(), QColor(1, 1, 1, 2))
        else:
            painter.fillRect(self.rect(), QColor("#fdfcf8"))
        x, y, scale = self.viewport()
        painter.translate(x, y)
        painter.scale(scale, scale)
        size = (self.width(), self.height()) if self.overlay else (BOARD_SIZE[0], self.logical_height)
        painter.setClipRect(QRectF(0, 0, *size))
        if not self.overlay:
            painter.setPen(QPen(QColor("#d5ddd8"), 1.3, Qt.PenStyle.DashLine))
            for y_break in range(BOARD_SIZE[1], self.logical_height, BOARD_SIZE[1]):
                painter.drawLine(QPointF(0, y_break), QPointF(BOARD_SIZE[0], y_break))
        objects = self.scene.objects
        if self.overlay:
            objects = {key: obj for key, obj in objects.items() if self.visible(obj)}
        geometry = objects | {key: obj for key, (obj, _) in self.preview.items()} if self.preview else objects
        for owner in ("student", "teacher"):
            for obj in objects.values():
                if obj.owner == owner and self.visible(obj) and obj.id not in self.preview and (
                        not self.moving or obj.id != self.moving[0].id):
                    render(painter, obj, geometry)
        for obj, progress in self.preview.values():
            if self.visible(obj):
                render(painter, obj, geometry, progress)
        for obj in self.focus.values():
            if self.visible(obj):
                render(painter, obj, objects)
        if self.moving:
            render(painter, self.moving[1], objects)
        if self.drag and self.tool in ("pen", "highlight"):
            render(painter, self.stroke("preview"), objects)
        selection = self.selection
        if len(self.drag) > 1 and self.tool == "region":
            selection = self.drag[0], self.drag[-1]
        if selection:
            a, b = selection
            rect = QRectF(QPointF(*a), QPointF(*b)).normalized()
            painter.fillRect(rect, QColor(35, 126, 219, 45))
            painter.setPen(QPen(QColor(COLORS["blue"]), 2, Qt.PenStyle.DashLine))
            painter.drawRect(rect)
        painter.end()

    def stroke(self, key):
        points = tuple(self.drag)
        xs, ys = zip(*points)
        high = self.tool == "highlight"
        return Object(key, "student_highlight" if high else "student_path",
                      (min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys)),
                      self.highlight_color if high else self.ink_color,
                      self.highlight_width if high else self.ink_width,
                      self.highlight_opacity if high else self.ink_opacity,
                      points=points, owner="student", capture_id=self.student_epoch if self.overlay else "")

    def press(self, pos):
        point = self.logical(pos)
        self.cursor = point
        if self.tool in ("pen", "highlight", "region"):
            self.drag = [point]
        elif self.tool in ("erase", "move"):
            for obj in reversed(tuple(self.scene.objects.values())):
                if self.visible(obj) and (self.tool != "move" or not obj.ends) and hit(
                        obj, QPointF(*point), self.scene.objects):
                    if self.tool == "erase":
                        self.scene.remove(obj.id)
                        self.on_edit()
                    else:
                        self.moving = (obj, obj, point)
                    break
        self.update()

    def move(self, pos):
        point = self.logical(pos)
        self.cursor = point
        if self.drag and point != self.drag[-1]:
            self.drag.append(point)
        if self.moving:
            obj, _, start = self.moving
            x, y, w, h = obj.rect
            dx = min(BOARD_SIZE[0]-x-w, max(-x, point[0]-start[0]))
            dy = min(self.logical_height-y-h, max(-y, point[1]-start[1]))
            points = obj.points
            if obj.kind in ("student_path", "student_highlight"):
                points = tuple((a+dx, b+dy) for a, b in points)
            self.moving = obj, replace(obj, rect=(x+dx, y+dy, w, h), points=points), start
        self.update()

    def release(self, pos):
        self.move(pos)
        if self.moving:
            self.scene.put(self.moving[1])
            self.moving = None
            self.on_edit()
        if self.drag:
            if self.tool == "region":
                a, b = self.drag[0], self.drag[-1]
                self.selection = (a, b) if abs(a[0]-b[0]) >= 4 and abs(a[1]-b[1]) >= 4 else None
            else:
                self.scene.put(self.stroke("s"+uuid4().hex))
            self.drag.clear()
            self.on_edit()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.press(event.position())

    def mouseMoveEvent(self, event):
        if self.drag or self.moving:
            self.move(event.position())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.release(event.position())

    def tabletEvent(self, event):
        from PySide6.QtCore import QEvent

        callbacks = {QEvent.Type.TabletPress: self.press, QEvent.Type.TabletMove: self.move,
                     QEvent.Type.TabletRelease: self.release}
        callback = callbacks.get(event.type())
        if callback:
            callback(event.position())
            event.accept()
