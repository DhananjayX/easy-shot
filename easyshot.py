#!/usr/bin/env python3
"""easy-shot: a ZoomIt-style zoom / draw / screenshot tool for Linux (X11)."""
import math
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QPointF, QRect, QRectF, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QIcon, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget
from Xlib import X, XK, display, error

# ---- Settings you may want to change ---------------------------------------
# action: (key, needs Shift). Ctrl is always part of the shortcut.
HOTKEYS = {
    "zoom": ("1", False),
    "draw": ("2", False),
    "timer": ("3", False),
    "snip": ("6", False),
    "snip_save": ("6", True),
}
BREAK_MINUTES = 10
SAVE_DIR = Path(QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)) / "easy-shot"
COLORS = {
    Qt.Key_R: "#ff0000", Qt.Key_G: "#00c800", Qt.Key_B: "#0050ff",
    Qt.Key_O: "#ff8000", Qt.Key_Y: "#ffe600", Qt.Key_P: "#ff40c0",
}
# ----------------------------------------------------------------------------


class Hotkeys(QObject):
    """Listens for global shortcuts on its own X connection and thread."""
    pressed = Signal(str)

    def __init__(self):
        super().__init__()
        self.display = display.Display()
        self.actions = {}
        self.failed = []
        root = self.display.screen().root
        for action, (key, shift) in HOTKEYS.items():
            code = self.display.keysym_to_keycode(XK.string_to_keysym(key))
            mods = X.ControlMask | (X.ShiftMask if shift else 0)
            catch = error.CatchError(error.BadAccess)
            # Grab every Caps Lock / Num Lock combination too.
            for locks in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
                root.grab_key(code, mods | locks, False, X.GrabModeAsync, X.GrabModeAsync, onerror=catch)
            self.display.sync()
            if catch.get_error():
                self.failed.append(f"Ctrl+{'Shift+' if shift else ''}{key}")
            self.actions[code, mods] = action

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        released_at = None
        while True:
            event = self.display.next_event()
            if event.type == X.KeyRelease:
                released_at = event.time
            elif event.type == X.KeyPress and event.time != released_at:
                # (auto-repeat sends a release and a press with the same time)
                mods = event.state & (X.ControlMask | X.ShiftMask)
                action = self.actions.get((event.detail, mods))
                if action:
                    self.pressed.emit(action)


class Overlay(QWidget):
    """Full-screen window above everything on one monitor."""
    closed = Signal()

    def __init__(self, app, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.X11BypassWindowManagerHint)
        self.app = app
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setMouseTracking(True)
        self.setGeometry(screen.geometry())

    def open(self):
        self.show()
        self.raise_()
        # The window bypasses the window manager, so take the focus ourselves.
        for delay in (0, 50, 200):
            QTimer.singleShot(delay, self, self.take_focus)

    def take_focus(self):
        if self.isVisible() and self.app.top_overlay() is self:
            self.app.focus_window(int(self.winId()))

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)

    def focusNextPrevChild(self, _next):
        return False  # deliver Tab as a normal key


@dataclass
class Shape:
    kind: str  # pen, line, arrow, rect, ellipse, text, fill
    color: QColor
    width: float = 0
    points: list = field(default_factory=list)
    text: str = ""
    highlight: bool = False

    def paint(self, p, area):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        if self.highlight:
            p.setCompositionMode(QPainter.CompositionMode_Multiply)
        width = self.width * (4 if self.highlight else 1)
        p.setPen(QPen(self.color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        a, b = (self.points[0], self.points[-1]) if self.points else (None, None)
        if self.kind == "fill":
            p.fillRect(area, self.color)
        elif self.kind == "text":
            p.setFont(self.font())
            metrics = QFontMetricsF(self.font())
            for i, line in enumerate(self.text.split("\n")):
                p.drawText(a + QPointF(0, metrics.ascent() + i * metrics.lineSpacing()), line)
        elif self.kind == "pen":
            if len(self.points) == 1:
                p.drawPoint(a)
            else:
                path = QPainterPath(a)
                for q, r in zip(self.points[1:], self.points[2:]):
                    path.quadTo(q, (q + r) / 2)
                path.lineTo(b)
                p.drawPath(path)
        elif self.kind == "line":
            p.drawLine(a, b)
        elif self.kind == "arrow":
            length = math.hypot(b.x() - a.x(), b.y() - a.y())
            if length > 1:
                along = (b - a) / length
                across = QPointF(-along.y(), along.x())
                size = min(length, 10 + width * 3)
                base = b - along * size
                p.drawLine(a, base)
                p.setBrush(self.color)
                p.setPen(Qt.NoPen)
                p.drawPolygon(QPolygonF([b, base + across * size / 2, base - across * size / 2]))
        elif self.kind == "rect":
            p.drawRect(QRectF(a, b).normalized())
        elif self.kind == "ellipse":
            p.drawEllipse(QRectF(a, b).normalized())
        p.restore()

    def font(self):
        font = QFont("Sans")
        font.setPixelSize(int(self.width))
        return font


class DrawOverlay(Overlay):
    """Frozen screen you can zoom into and draw on."""

    def __init__(self, app, screen, shot, zooming):
        super().__init__(app, screen)
        self.base = shot
        self.canvas = QPixmap(shot)
        self.zooming = zooming
        self.zoom = 2.0 if zooming else 1.0
        self.shapes = []
        self.current = None
        self.typing = None
        self.tab_held = False
        self.setCursor(Qt.BlankCursor if zooming else Qt.CrossCursor)

    # -- rendering --
    def source_rect(self):
        """Part of the screenshot that is visible, in screen coordinates."""
        w, h = self.width() / self.zoom, self.height() / self.zoom
        mouse = self.mapFromGlobal(QCursor.pos())
        # The point under the cursor stays under the cursor.
        x = mouse.x() * (1 - 1 / self.zoom)
        y = mouse.y() * (1 - 1 / self.zoom)
        return QRectF(min(max(x, 0), self.width() - w), min(max(y, 0), self.height() - h), w, h)

    def paintEvent(self, _event):
        p = QPainter(self)
        if self.zooming:
            r, dpr = self.source_rect(), self.canvas.devicePixelRatio()
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF(self.rect()), self.canvas,
                         QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr))
            return
        p.drawPixmap(0, 0, self.canvas)
        if self.current:
            self.current.paint(p, self.rect())
        if self.typing:
            self.typing.paint(p, self.rect())
            metrics = QFontMetricsF(self.typing.font())
            lines = self.typing.text.split("\n")
            top = self.typing.points[0] + QPointF(metrics.horizontalAdvance(lines[-1]) + 2,
                                                  (len(lines) - 1) * metrics.lineSpacing())
            p.setPen(QPen(self.typing.color, 2))
            p.drawLine(top, top + QPointF(0, metrics.height()))

    def commit(self, shape):
        self.shapes.append(shape)
        p = QPainter(self.canvas)
        shape.paint(p, self.rect())
        p.end()
        self.update()

    def rebuild(self, shapes):
        self.shapes = []
        self.canvas = QPixmap(self.base)
        for shape in shapes:
            self.commit(shape)
        self.update()

    def finish_text(self):
        typing, self.typing = self.typing, None
        if typing and typing.text.strip():
            self.commit(typing)
        self.update()

    def image(self):
        """What is on screen now, without the text caret."""
        self.finish_text()
        return self.grab() if self.zooming else self.canvas

    def freeze_zoom(self):
        """Leave zoom mode and draw on the zoomed picture."""
        self.base = self.grab()
        self.canvas = QPixmap(self.base)
        self.zooming = False
        self.setCursor(Qt.CrossCursor)

    # -- mouse --
    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.close()
        elif event.button() == Qt.LeftButton:
            if self.zooming:
                self.freeze_zoom()
            if self.typing:
                self.finish_text()
                return
            mods = event.modifiers()
            ctrl, shift = bool(mods & Qt.ControlModifier), bool(mods & Qt.ShiftModifier)
            kind = ("arrow" if ctrl and shift else "rect" if ctrl else "line" if shift
                    else "ellipse" if self.tab_held else "pen")
            self.current = Shape(kind, self.app.color, self.app.pen_width, [event.position()],
                                 highlight=self.app.highlight)
            self.update()

    def mouseMoveEvent(self, event):
        if self.current:
            if self.current.kind == "pen":
                self.current.points.append(event.position())
            else:
                self.current.points[1:] = [event.position()]
        if self.current or self.zooming:
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.current:
            shape, self.current = self.current, None
            if shape.kind == "pen" or len(shape.points) > 1:
                self.commit(shape)
            self.update()

    def wheelEvent(self, event):
        # Holding Alt or a sideways wheel reports the movement on x.
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta:
            self.step(1 if delta > 0 else -1)

    def step(self, direction):
        """Wheel or Up/Down: zoom level, text size or pen width."""
        if self.zooming:
            self.zoom = min(max(self.zoom * 1.2 ** direction, 1.0), 10.0)
        elif self.typing:
            self.app.text_size = min(max(self.app.text_size + 4 * direction, 12), 200)
            self.typing.width = self.app.text_size
        else:
            self.app.pen_width = min(max(self.app.pen_width + direction, 1), 60)
            if self.current:
                self.current.width = self.app.pen_width
        self.update()

    # -- keyboard --
    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        ctrl, shift = bool(mods & Qt.ControlModifier), bool(mods & Qt.ShiftModifier)
        if ctrl and key == Qt.Key_C:
            self.app.copy(self.image())
        elif ctrl and key == Qt.Key_S:
            self.app.save(self.image())
        elif key in (Qt.Key_Up, Qt.Key_Down):
            self.step(1 if key == Qt.Key_Up else -1)
        elif self.typing:
            self.type_key(event)
        elif key == Qt.Key_Escape:
            self.close()
        elif self.zooming:
            return
        elif ctrl and key == Qt.Key_Z:
            self.rebuild(self.shapes[:-1])
        elif ctrl:
            return
        elif key == Qt.Key_Tab:
            self.tab_held = True
        elif key in COLORS:
            self.app.color = QColor(COLORS[key])
            self.app.highlight = shift
        elif key == Qt.Key_E:
            self.rebuild([])
        elif key in (Qt.Key_W, Qt.Key_K):
            self.commit(Shape("fill", QColor("white" if key == Qt.Key_W else "black")))
        elif key == Qt.Key_T and not self.current:
            position = QPointF(self.mapFromGlobal(QCursor.pos()))
            self.typing = Shape("text", self.app.color, self.app.text_size, [position])
            self.update()

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Tab and not event.isAutoRepeat():
            self.tab_held = False

    def type_key(self, event):
        if event.key() == Qt.Key_Escape:
            self.finish_text()
            return
        if event.key() == Qt.Key_Backspace:
            self.typing.text = self.typing.text[:-1]
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.typing.text += "\n"
        elif event.text().isprintable():
            self.typing.text += event.text()
        self.update()


class SnipOverlay(Overlay):
    """Drag a rectangle to take a screenshot of it."""

    def __init__(self, app, screen, shot, save):
        super().__init__(app, screen)
        self.shot = shot
        self.save = save
        self.start = self.end = None
        self.setCursor(Qt.CrossCursor)

    def selection(self):
        if self.start is None:
            return QRect()
        x1, x2 = sorted((self.start.x(), self.end.x()))
        y1, y2 = sorted((self.start.y(), self.end.y()))
        return QRect(x1, y1, x2 - x1, y2 - y1) & self.rect()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self.shot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        r = self.selection()
        if not r.isEmpty():
            p.setClipRect(r)
            p.drawPixmap(0, 0, self.shot)
            p.setClipping(False)
            p.setPen(QPen(QColor("#ff3030"), 1))
            p.drawRect(r.adjusted(-1, -1, 0, 0))
            label = f"{r.width()} × {r.height()}"
            y = r.top() - 8 if r.top() > 24 else r.top() + 18
            p.setPen(Qt.white)
            p.drawText(r.left() + 4, y, label)

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.close()
        elif event.button() == Qt.LeftButton:
            self.start = self.end = event.position().toPoint()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.start is not None:
            self.end = event.position().toPoint()
            r = self.selection()
            if r.width() > 3 and r.height() > 3:
                self.finish(r)
            else:
                self.start = None
                self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.finish(self.rect())

    def finish(self, r):
        dpr = self.shot.devicePixelRatio()
        crop = self.shot.copy(QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr).toRect())
        self.close()
        if self.save:
            self.app.save(crop)
        else:
            self.app.copy(crop)


class TimerOverlay(Overlay):
    """Break countdown."""

    def __init__(self, app, screen):
        super().__init__(app, screen)
        self.deadline = time.monotonic() + BREAK_MINUTES * 60
        ticker = QTimer(self)
        ticker.timeout.connect(self.update)
        ticker.start(200)
        self.setCursor(Qt.BlankCursor)

    def paintEvent(self, _event):
        left = max(0, math.ceil(self.deadline - time.monotonic()))
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        font = QFont("Sans", weight=QFont.Bold)
        font.setPixelSize(self.height() // 4)
        p.setFont(font)
        p.setPen(QColor("#d00000"))
        p.drawText(self.rect(), Qt.AlignCenter, f"{left // 60}:{left % 60:02d}")

    def adjust(self, direction):
        self.deadline = max(self.deadline, time.monotonic()) + 60 * direction
        self.update()

    def wheelEvent(self, event):
        if event.angleDelta().y():
            self.adjust(1 if event.angleDelta().y() > 0 else -1)

    def mousePressEvent(self, _event):
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        elif event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.adjust(1 if event.key() == Qt.Key_Up else -1)


class EasyShot(QObject):
    def __init__(self):
        super().__init__()
        self.color = QColor(COLORS[Qt.Key_R])
        self.highlight = False
        self.pen_width = 4
        self.text_size = 36
        self.overlays = []  # a snip can sit on top of a drawing
        self.x = display.Display()
        self.previous_focus = None

        self.tray = QSystemTrayIcon(self.make_icon(), self)
        self.tray.setToolTip("easy-shot")
        self.menu = QMenu()
        for action, label in (("zoom", "Zoom\tCtrl+1"), ("draw", "Draw\tCtrl+2"), ("timer", "Break timer\tCtrl+3"),
                              ("snip", "Screenshot to clipboard\tCtrl+6"),
                              ("snip_save", "Screenshot to file\tCtrl+Shift+6")):
            # Wait for the menu to disappear before capturing the screen.
            self.menu.addAction(label, lambda a=action: QTimer.singleShot(300, lambda: self.trigger(a)))
        self.menu.addSeparator()
        self.menu.addAction("Quit", QApplication.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.show()

        self.hotkeys = Hotkeys()
        self.hotkeys.pressed.connect(self.trigger)
        self.hotkeys.start()
        if self.hotkeys.failed:
            self.notify("Shortcuts already used by another program: " + ", ".join(self.hotkeys.failed))

    @staticmethod
    def make_icon():
        """White scissors on a red tile, readable on light and dark panels."""
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#e53935"))
        p.drawRoundedRect(0, 0, 64, 64, 14, 14)
        for side in (1, -1):  # the two halves mirror each other
            p.save()
            p.translate(32, 0)
            p.scale(side, 1)
            p.setPen(Qt.NoPen)
            p.setBrush(Qt.white)
            p.drawPolygon(QPolygonF([QPointF(13, 6), QPointF(15, 14), QPointF(-6, 42), QPointF(-11, 39)]))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(Qt.white, 6))
            p.drawEllipse(QPointF(-13, 47), 8, 8)
            p.restore()
        p.end()
        return QIcon(pixmap)

    # -- overlays --
    def top_overlay(self):
        return self.overlays[-1] if self.overlays else None

    def trigger(self, action):
        top = self.top_overlay()
        snipping = action in ("snip", "snip_save")
        if isinstance(top, SnipOverlay) or (top and not snipping):
            top.close()  # pressing a shortcut again leaves the mode
            return
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if action == "timer":
            overlay = TimerOverlay(self, screen)
        else:
            shot = screen.grabWindow(0)
            if shot.isNull():
                self.notify("Could not capture the screen.")
                return
            if snipping:
                overlay = SnipOverlay(self, screen, shot, action == "snip_save")
            else:
                overlay = DrawOverlay(self, screen, shot, action == "zoom")
        if not self.overlays:
            self.previous_focus = self.x.get_input_focus().focus
        self.overlays.append(overlay)
        overlay.closed.connect(lambda: self.on_closed(overlay))
        overlay.open()

    def on_closed(self, overlay):
        if overlay not in self.overlays:
            return
        self.overlays.remove(overlay)
        if self.overlays:
            self.overlays[-1].take_focus()
        elif getattr(self.previous_focus, "id", None):
            self.focus_window(self.previous_focus.id)

    def focus_window(self, window_id):
        # The window may be gone or not mapped yet; both are harmless here.
        catch = error.CatchError(error.BadWindow, error.BadMatch)
        window = self.x.create_resource_object("window", window_id)
        window.set_input_focus(X.RevertToParent, X.CurrentTime, onerror=catch)
        self.x.sync()

    # -- output --
    def notify(self, message):
        print(message, flush=True)
        self.tray.showMessage("easy-shot", message, self.tray.icon(), 2500)

    def copy(self, pixmap):
        QGuiApplication.clipboard().setPixmap(pixmap)
        self.notify("Copied to clipboard")

    def save(self, pixmap):
        path = SAVE_DIR / f"{datetime.now():%Y-%m-%d_%H-%M-%S-%f}.png"
        try:
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            saved = pixmap.save(str(path))
        except OSError:
            saved = False
        self.notify(f"Saved {path}" if saved else f"Could not save {path}")


def main():
    if not os.environ.get("DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        sys.exit("easy-shot needs an X11 session; Wayland blocks global shortcuts and screen capture.")
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(sys.argv)
    app.setApplicationName("easy-shot")
    app.setQuitOnLastWindowClosed(False)
    runtime = QStandardPaths.writableLocation(QStandardPaths.RuntimeLocation)
    lock = QLockFile(f"{runtime}/easy-shot.lock")
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        sys.exit("easy-shot is already running.")
    easy_shot = EasyShot()  # noqa: F841 (keep a reference)
    print("easy-shot is running. Ctrl+1 zoom, Ctrl+2 draw, Ctrl+3 timer, Ctrl+6 screenshot.", flush=True)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
