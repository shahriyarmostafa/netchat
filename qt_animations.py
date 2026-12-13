"""Fluid iOS & One UI/ColorOS spring motion primitives for PySide6."""

from __future__ import annotations

import math
from typing import Callable, Optional

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from qt_theme import build_stylesheet, palette


def fade_in(widget: QWidget, duration: int = 260) -> None:
    """Smoothly fade a widget in and release its opacity effect on completion."""
    if widget is None:
        return
    prev: Optional[QPropertyAnimation] = getattr(widget, "_nc_fade_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()

    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)

    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _cleanup() -> None:
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_cleanup)
    setattr(widget, "_nc_fade_anim", anim)
    anim.start()


def animate_toast_in(widget: QWidget, duration: int = 280) -> None:
    """Dynamic-Island-style smooth toast fade entrance."""
    fade_in(widget, duration=duration)


def animate_popup_enter(
    widget: QWidget,
    final_pos: QPoint,
    dy: int = 12,
    duration: int = 280,
) -> None:
    """Fluid One UI / iOS spring slide + fade entrance for popup surfaces."""
    prev: Optional[QParallelAnimationGroup] = getattr(widget, "_nc_popup_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()

    widget.setWindowOpacity(0.0)
    widget.move(final_pos + QPoint(0, dy))
    widget.show()

    curve = QEasingCurve(QEasingCurve.Type.OutBack)
    curve.setOvershoot(0.95)

    group = QParallelAnimationGroup(widget)
    pos_anim = QPropertyAnimation(widget, b"pos", group)
    pos_anim.setDuration(duration)
    pos_anim.setStartValue(final_pos + QPoint(0, dy))
    pos_anim.setEndValue(final_pos)
    pos_anim.setEasingCurve(curve)

    op_anim = QPropertyAnimation(widget, b"windowOpacity", group)
    op_anim.setDuration(max(150, duration - 50))
    op_anim.setStartValue(0.0)
    op_anim.setEndValue(1.0)
    op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    group.addAnimation(pos_anim)
    group.addAnimation(op_anim)
    setattr(widget, "_nc_popup_anim", group)
    group.start()


def animate_kpi_number(label: QLabel, target_val: int, duration: int = 300) -> None:
    """Smoothly roll integer KPI counter from its current value to target_val."""
    cur_txt = label.text().strip()
    try:
        start_val = int(cur_txt)
    except ValueError:
        label.setText(str(target_val))
        return
    if start_val == target_val:
        return
    prev: Optional[QVariantAnimation] = getattr(label, "_nc_num_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()
    anim = QVariantAnimation(label)
    anim.setDuration(duration)
    anim.setStartValue(start_val)
    anim.setEndValue(target_val)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.valueChanged.connect(lambda v: label.setText(str(int(round(float(v))))))
    setattr(label, "_nc_num_anim", anim)
    anim.start()


class HoverShadowFilter(QObject):
    """Event filter adding soft gallery-frame shadow elevation on hover."""

    def __init__(self, target: QWidget, blur_idle: float = 10.0, blur_hover: float = 26.0) -> None:
        super().__init__(target)
        self._target = target
        self._blur_idle = blur_idle
        self._blur_hover = blur_hover
        self._effect: Optional[QGraphicsDropShadowEffect] = None
        self._blur_anim: Optional[QPropertyAnimation] = None
        self._off_anim: Optional[QPropertyAnimation] = None

    def _ensure_effect(self) -> QGraphicsDropShadowEffect:
        cur = self._target.graphicsEffect()
        if isinstance(cur, QGraphicsDropShadowEffect):
            self._effect = cur
            return cur
        eff = QGraphicsDropShadowEffect(self._target)
        eff.setColor(QColor(15, 23, 42, 42))
        eff.setBlurRadius(self._blur_idle)
        eff.setOffset(0.0, 2.0)
        self._target.setGraphicsEffect(eff)
        self._effect = eff
        return eff

    def _animate(self, blur_end: float, y_end: float, duration: int = 220) -> None:
        eff = self._ensure_effect()
        for anim in (self._blur_anim, self._off_anim):
            if anim is not None and anim.state() == QAbstractAnimation.State.Running:
                anim.stop()

        ba = QPropertyAnimation(eff, b"blurRadius", self)
        ba.setDuration(duration)
        ba.setStartValue(eff.blurRadius())
        ba.setEndValue(blur_end)
        ba.setEasingCurve(QEasingCurve.Type.OutCubic)

        oa = QPropertyAnimation(eff, b"offset", self)
        oa.setDuration(duration)
        oa.setStartValue(eff.offset())
        oa.setEndValue(QPointF(0.0, y_end))
        oa.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._blur_anim = ba
        self._off_anim = oa
        ba.start()
        oa.start()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._target:
            et = event.type()
            if et == QEvent.Type.Enter:
                self._animate(self._blur_hover, 6.0, 200)
            elif et == QEvent.Type.Leave:
                self._animate(self._blur_idle, 2.0, 250)
        return super().eventFilter(watched, event)


def install_hover_shadow(widget: QWidget, blur_idle: float = 10.0, blur_hover: float = 26.0) -> HoverShadowFilter:
    """Attach a HoverShadowFilter to a card widget."""
    flt = HoverShadowFilter(widget, blur_idle=blur_idle, blur_hover=blur_hover)
    widget.installEventFilter(flt)
    setattr(widget, "_nc_hover_filter", flt)
    return flt


class PressSpringFilter(QObject):
    """Tactile iOS/One UI hover bloom + press-compression shadow spring."""

    def __init__(self, target: QWidget) -> None:
        super().__init__(target)
        self._target = target
        self._blur_anim: Optional[QPropertyAnimation] = None
        self._off_anim: Optional[QPropertyAnimation] = None

    def _ensure_effect(self) -> QGraphicsDropShadowEffect:
        cur = self._target.graphicsEffect()
        if isinstance(cur, QGraphicsDropShadowEffect):
            return cur
        eff = QGraphicsDropShadowEffect(self._target)
        eff.setColor(QColor(37, 99, 235, 58))
        eff.setBlurRadius(8.0)
        eff.setOffset(0.0, 2.0)
        self._target.setGraphicsEffect(eff)
        return eff

    def _animate(self, blur_end: float, y_end: float, duration: int, curve_type: QEasingCurve.Type) -> None:
        eff = self._ensure_effect()
        for anim in (self._blur_anim, self._off_anim):
            if anim is not None and anim.state() == QAbstractAnimation.State.Running:
                anim.stop()
        curve = QEasingCurve(curve_type)
        if curve_type == QEasingCurve.Type.OutBack:
            curve.setOvershoot(1.1)

        ba = QPropertyAnimation(eff, b"blurRadius", self)
        ba.setDuration(duration)
        ba.setStartValue(eff.blurRadius())
        ba.setEndValue(blur_end)
        ba.setEasingCurve(curve)

        oa = QPropertyAnimation(eff, b"offset", self)
        oa.setDuration(duration)
        oa.setStartValue(eff.offset())
        oa.setEndValue(QPointF(0.0, y_end))
        oa.setEasingCurve(curve)

        self._blur_anim = ba
        self._off_anim = oa
        ba.start()
        oa.start()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._target and self._target.isEnabled():
            et = event.type()
            if et == QEvent.Type.Enter:
                self._animate(18.0, 4.0, 180, QEasingCurve.Type.OutCubic)
            elif et == QEvent.Type.Leave:
                self._animate(8.0, 2.0, 220, QEasingCurve.Type.OutCubic)
            elif et == QEvent.Type.MouseButtonPress:
                self._animate(4.0, 0.5, 90, QEasingCurve.Type.OutQuad)
            elif et == QEvent.Type.MouseButtonRelease:
                self._animate(18.0, 4.0, 220, QEasingCurve.Type.OutBack)
        return super().eventFilter(watched, event)


def install_press_spring(widget: QWidget) -> PressSpringFilter:
    """Attach a PressSpringFilter to an interactive button."""
    flt = PressSpringFilter(widget)
    widget.installEventFilter(flt)
    setattr(widget, "_nc_press_filter", flt)
    return flt


def smooth_scroll_to_bottom(scroll_area: QScrollArea, duration: int = 300) -> None:
    """Animate vertical scrollbar smoothly to bottom with OutQuart physics."""
    sb = scroll_area.verticalScrollBar()
    if sb is None:
        return
    target = sb.maximum()
    if sb.value() >= target:
        return
    prev: Optional[QPropertyAnimation] = getattr(scroll_area, "_nc_scroll_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()
    anim = QPropertyAnimation(sb, b"value", scroll_area)
    anim.setDuration(duration)
    anim.setStartValue(sb.value())
    anim.setEndValue(target)
    anim.setEasingCurve(QEasingCurve.Type.OutQuart)
    setattr(scroll_area, "_nc_scroll_anim", anim)
    anim.start()


def animate_height_toggle(
    widget: QWidget,
    show: bool,
    expanded_height: int,
    duration: int = 280,
) -> None:
    """Smoothly expand or collapse a panel's maximumHeight."""
    prev: Optional[QPropertyAnimation] = getattr(widget, "_nc_height_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()

    if show:
        start_h = widget.height() if widget.isVisible() else 0
        widget.setMaximumHeight(start_h)
        widget.show()
        end_h = expanded_height
    else:
        start_h = widget.height() if widget.isVisible() else 0
        end_h = 0

    anim = QPropertyAnimation(widget, b"maximumHeight", widget)
    anim.setDuration(duration)
    anim.setStartValue(start_h)
    anim.setEndValue(end_h)
    anim.setEasingCurve(QEasingCurve.Type.OutQuart)

    def _done() -> None:
        if not show:
            widget.hide()
            widget.setMaximumHeight(expanded_height)

    anim.finished.connect(_done)
    setattr(widget, "_nc_height_anim", anim)
    anim.start()


def animate_width_toggle(
    widget: QWidget,
    show: bool,
    expanded_width: int,
    duration: int = 320,
) -> None:
    """Smoothly expand or collapse a sidebar drawer's width with OutQuart physics."""
    prev: Optional[QPropertyAnimation] = getattr(widget, "_nc_width_anim", None)
    if prev is not None and prev.state() == QAbstractAnimation.State.Running:
        prev.stop()

    widget.setMinimumWidth(0)
    if show:
        start_w = widget.width() if widget.isVisible() else 0
        widget.setMaximumWidth(start_w)
        widget.show()
        end_w = expanded_width
    else:
        start_w = widget.width() if widget.isVisible() else 0
        end_w = 0

    anim = QPropertyAnimation(widget, b"maximumWidth", widget)
    anim.setDuration(duration)
    anim.setStartValue(start_w)
    anim.setEndValue(end_w)
    anim.setEasingCurve(QEasingCurve.Type.OutQuart)

    def _done() -> None:
        if show:
            widget.setMinimumWidth(expanded_width)
            widget.setMaximumWidth(expanded_width)
        else:
            widget.hide()
            widget.setMaximumWidth(expanded_width)

    anim.finished.connect(_done)
    setattr(widget, "_nc_width_anim", anim)
    anim.start()


class FluidSegmentedPill(QWidget):
    """iOS/One UI pill segmented control with a physically sliding thumb."""

    def __init__(
        self,
        options: list[str],
        on_change: Optional[Callable[[int], None]] = None,
        theme: str = "light",
        height: int = 34,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._options = list(options)
        self._on_change = on_change
        self._theme = theme
        self._index = 0
        self._thumb_x = 0.0
        self._thumb_w = 0.0
        self._init_done = False

        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(300)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(0.95)
        self._anim.setEasingCurve(curve)
        self._anim.valueChanged.connect(self._on_anim_step)

    def current_index(self) -> int:
        return self._index

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_label(self, idx: int, text: str) -> None:
        if 0 <= idx < len(self._options):
            self._options[idx] = text
            self.updateGeometry()
            if self._init_done:
                x, w = self._segment_rect(self._index)
                self._thumb_x, self._thumb_w = x, w
            self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._font_for_labels(bold=True))
        seg_w = max((fm.horizontalAdvance(opt) + 28 for opt in self._options), default=64)
        total_w = seg_w * max(1, len(self._options)) + 6
        return QSize(total_w, self.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _font_for_labels(self, bold: bool = False) -> QFont:
        f = QFont(self.font())
        f.setPointSize(9)
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
        return f

    def _segment_rect(self, idx: int) -> tuple[float, float]:
        n = max(1, len(self._options))
        pad = 3.0
        inner_w = max(0.0, self.width() - 2.0 * pad)
        sw = inner_w / n
        return pad + idx * sw, sw

    def set_index(self, idx: int, animate: bool = True, notify: bool = False) -> None:
        if not self._options:
            return
        idx = max(0, min(len(self._options) - 1, idx))
        changed = idx != self._index
        self._index = idx
        tx, tw = self._segment_rect(idx)

        if not animate or self.width() <= 0 or not self.isVisible():
            self._thumb_x = tx
            self._thumb_w = tw
            self._init_done = True
            self.update()
        else:
            if not self._init_done:
                self._thumb_x, self._thumb_w = tx, tw
                self._init_done = True
                self.update()
            else:
                if self._anim.state() == QAbstractAnimation.State.Running:
                    self._anim.stop()
                self._start_x = self._thumb_x
                self._start_w = self._thumb_w
                self._end_x = tx
                self._end_w = tw
                self._anim.setStartValue(0.0)
                self._anim.setEndValue(1.0)
                self._anim.start()

        if notify and changed and self._on_change is not None:
            self._on_change(idx)

    def _on_anim_step(self, t_val: float) -> None:
        t = float(t_val)
        self._thumb_x = self._start_x + (self._end_x - self._start_x) * t
        self._thumb_w = self._start_w + (self._end_w - self._start_w) * t
        self.update()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)
        if self._anim.state() != QAbstractAnimation.State.Running:
            tx, tw = self._segment_rect(self._index)
            self._thumb_x, self._thumb_w = tx, tw
            self._init_done = True

    def mousePressEvent(self, event: object) -> None:
        if not self._options or self.width() <= 0:
            return
        pos_x = event.position().x()
        pad = 3.0
        sw = max(1.0, (self.width() - 2.0 * pad) / len(self._options))
        idx = int((pos_x - pad) // sw)
        idx = max(0, min(len(self._options) - 1, idx))
        self.set_index(idx, animate=True, notify=True)

    def paintEvent(self, _event: object) -> None:
        if not self._options:
            return
        if not self._init_done:
            self._thumb_x, self._thumb_w = self._segment_rect(self._index)
            self._init_done = True

        p = palette(self._theme)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        r = h / 2.0

        # Track pill (dark OLED glass)
        track_col = QColor("#111623")
        track_border = QColor(p["border"])
        painter.setBrush(track_col)
        painter.setPen(track_border)
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), r, r)

        # Sliding elevated thumb pill
        if self._thumb_w > 2.0:
            th = h - 6.0
            tr = th / 2.0
            thumb_col = QColor("#1A2234")
            thumb_border = QColor("#2D3750")
            painter.setBrush(thumb_col)
            painter.setPen(thumb_border)
            painter.drawRoundedRect(QRectF(self._thumb_x + 1.0, 3.0, max(2.0, self._thumb_w - 2.0), th), tr, tr)

        # Labels
        for i, text in enumerate(self._options):
            sx, sw = self._segment_rect(i)
            active = i == self._index
            painter.setFont(self._font_for_labels(bold=active))
            col = QColor(p["text_primary"] if active else p["text_secondary"])
            painter.setPen(col)
            painter.drawText(QRectF(sx, 0.0, sw, h), Qt.AlignmentFlag.AlignCenter, text)

        painter.end()


class FluidStack(QStackedWidget):
    """QStackedWidget with iOS horizontal slide + crossfade page transitions."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._overlay: Optional[QLabel] = None
        self._slide_group: Optional[QParallelAnimationGroup] = None

    def slide_to(self, index: int, direction: int = 0, duration: int = 280) -> None:
        """Transition smoothly to page index with directional slide and fade."""
        if index < 0 or index >= self.count() or index == self.currentIndex():
            return

        prev_w = self.currentWidget()
        if not self.isVisible() or self.width() <= 0 or prev_w is None:
            self.setCurrentIndex(index)
            return

        if direction == 0:
            direction = 1 if index > self.currentIndex() else -1

        if self._slide_group is not None and self._slide_group.state() == QAbstractAnimation.State.Running:
            self._slide_group.stop()
        if self._overlay is not None:
            self._overlay.deleteLater()
            self._overlay = None

        snap = prev_w.grab()
        self.setCurrentIndex(index)
        next_w = self.currentWidget()
        if next_w is None:
            return

        overlay = QLabel(self)
        overlay.setPixmap(snap)
        overlay.setGeometry(0, 0, self.width(), self.height())
        overlay.show()
        overlay.raise_()
        self._overlay = overlay

        ov_eff = QGraphicsOpacityEffect(overlay)
        ov_eff.setOpacity(1.0)
        overlay.setGraphicsEffect(ov_eff)

        group = QParallelAnimationGroup(self)

        ov_pos = QPropertyAnimation(overlay, b"pos", group)
        ov_pos.setDuration(max(160, duration - 30))
        ov_pos.setStartValue(QPoint(0, 0))
        ov_pos.setEndValue(QPoint(-direction * 28, 0))
        ov_pos.setEasingCurve(QEasingCurve.Type.OutCubic)

        ov_op = QPropertyAnimation(ov_eff, b"opacity", group)
        ov_op.setDuration(max(140, duration - 60))
        ov_op.setStartValue(1.0)
        ov_op.setEndValue(0.0)
        ov_op.setEasingCurve(QEasingCurve.Type.OutCubic)

        in_pos = QPropertyAnimation(next_w, b"pos", group)
        in_pos.setDuration(duration)
        in_pos.setStartValue(QPoint(direction * 28, 0))
        in_pos.setEndValue(QPoint(0, 0))
        in_pos.setEasingCurve(QEasingCurve.Type.OutQuart)

        group.addAnimation(ov_pos)
        group.addAnimation(ov_op)
        group.addAnimation(in_pos)

        def _cleanup() -> None:
            if self._overlay is overlay:
                self._overlay = None
            overlay.deleteLater()
            next_w.move(0, 0)

        group.finished.connect(_cleanup)
        self._slide_group = group
        group.start()


class PulsingDot(QWidget):
    """Breathing status indicator dot driven by QVariantAnimation."""

    def __init__(self, color: str = "#4ade80", size: int = 12, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._pulse = 0.0
        self._active = True
        self.setFixedSize(size, size)

        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(2200)
        self._anim.setLoopCount(-1)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._anim.valueChanged.connect(self._on_step)
        self._anim.start()

    def _on_step(self, val: float) -> None:
        self._pulse = float(val)
        self.update()

    def set_color(self, color: str, pulsing: bool = True) -> None:
        """Update dot color and whether the outer halo breathes."""
        self._color = QColor(color)
        self._active = pulsing
        if pulsing and self._anim.state() != QAbstractAnimation.State.Running:
            self._anim.start()
        elif not pulsing and self._anim.state() == QAbstractAnimation.State.Running:
            self._anim.stop()
            self._pulse = 0.0
        self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self._active:
            halo = QColor(self._color)
            halo.setAlpha(int(95 * (1.0 - self._pulse * 0.65)))
            painter.setBrush(halo)
            painter.setPen(Qt.PenStyle.NoPen)
            r_halo = 3.2 + 2.4 * self._pulse
            painter.drawEllipse(QPointF(cx, cy), r_halo, r_halo)

        painter.setBrush(self._color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        painter.end()


EMOJI_CATEGORIES: list[tuple[str, list[str]]] = [
    ("Smileys", ["😀", "😂", "🥹", "😊", "😍", "😎", "🤩", "🤔", "😮", "😢", "😭", "🥳"]),
    ("Gestures", ["👍", "👎", "👏", "🙌", "🤝", "✌️", "🤞", "🫶", "🙏", "💪", "👀", "🫡"]),
    ("Hearts", ["❤️", "🧡", "💛", "💚", "💙", "💜", "🖤", "🤍", "💖", "✨", "🔥", "⚡"]),
    ("Objects", ["🚀", "💻", "🔒", "🎉", "✅", "❌", "📌", "📎", "🎵", "☕", "🌙", "💎"]),
]


def _clamp_to_screen(anchor: QWidget, target_w: int, target_h: int) -> QPoint:
    """Compute screen-clamped position directly above anchor widget."""
    top_left = anchor.mapToGlobal(QPoint(0, 0))
    x = top_left.x() + (anchor.width() - target_w) // 2
    y = top_left.y() - target_h - 8
    screen = anchor.screen() or QGuiApplication.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        x = max(geo.left() + 8, min(x, geo.right() - target_w - 8))
        if y < geo.top() + 8:
            y = top_left.y() + anchor.height() + 8
        y = max(geo.top() + 8, min(y, geo.bottom() - target_h - 8))
    return QPoint(x, y)


class ReactionBarPopup(QFrame):
    """Floating pill capsule bar for quick emoji message reactions."""

    def __init__(
        self,
        emojis: list[str],
        on_pick: Callable[[str], None],
        theme: str = "light",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 12)

        board = QFrame()
        board.setObjectName("PopupBoard")
        board.setStyleSheet(build_stylesheet(theme))
        eff = QGraphicsDropShadowEffect(board)
        eff.setBlurRadius(24.0)
        eff.setOffset(0.0, 6.0)
        eff.setColor(QColor(0, 0, 0, 58))
        board.setGraphicsEffect(eff)

        row = QHBoxLayout(board)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(4)
        for em in emojis:
            btn = QPushButton(em)
            btn.setObjectName("EmojiCell")
            btn.setFixedSize(34, 34)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, e=em: self._pick(e, on_pick))
            row.addWidget(btn)

        outer.addWidget(board)
        self.adjustSize()

    def _pick(self, emoji: str, on_pick: Callable[[str], None]) -> None:
        self.close()
        on_pick(emoji)

    def popup_near(self, anchor: QWidget) -> None:
        """Show capsule centered above anchor widget with spring slide entrance."""
        self.adjustSize()
        animate_popup_enter(self, _clamp_to_screen(anchor, self.width(), self.height()), dy=10, duration=250)


class EmojiBoardPopup(QFrame):
    """Floating One UI / iOS rounded emoji board with sliding pill category tabs."""

    def __init__(
        self,
        on_pick: Callable[[str], None],
        theme: str = "light",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._on_pick = on_pick

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 12)

        self._board = QFrame()
        self._board.setObjectName("PopupBoard")
        self._board.setMinimumWidth(380)
        self._board.setStyleSheet(build_stylesheet(theme))
        eff = QGraphicsDropShadowEffect(self._board)
        eff.setBlurRadius(28.0)
        eff.setOffset(0.0, 8.0)
        eff.setColor(QColor(0, 0, 0, 68))
        self._board.setGraphicsEffect(eff)

        lay = QVBoxLayout(self._board)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        self._tabs_pill = FluidSegmentedPill(
            [cat[0] for cat in EMOJI_CATEGORIES],
            on_change=lambda i: self._select_category(i, animate=True),
            theme=theme,
            height=34,
        )
        lay.addWidget(self._tabs_pill)

        self._grid_host = QWidget()
        self._grid_host.setStyleSheet("background: transparent;")
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(6)
        lay.addWidget(self._grid_host)

        outer.addWidget(self._board)
        self._select_category(0, animate=False)

    def _select_category(self, idx: int, animate: bool = False) -> None:
        if self._tabs_pill.current_index() != idx:
            self._tabs_pill.set_index(idx, animate=animate, notify=False)

        while self._grid.count():
            item = self._grid.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

        _, emojis = EMOJI_CATEGORIES[idx]
        for pos, em in enumerate(emojis):
            btn = QPushButton(em)
            btn.setObjectName("EmojiCell")
            btn.setFixedSize(38, 38)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, e=em: self._pick(e))
            self._grid.addWidget(btn, pos // 7, pos % 7)

        self.adjustSize()
        if animate:
            fade_in(self._grid_host, 180)

    def _pick(self, emoji: str) -> None:
        self.close()
        self._on_pick(emoji)

    def popup_above(self, anchor: QWidget) -> None:
        """Show emoji board cleanly above anchor widget with spring slide entrance."""
        self.adjustSize()
        animate_popup_enter(self, _clamp_to_screen(anchor, self.width(), self.height()), dy=12, duration=280)


class AmbientAuraFrame(QFrame):
    """OLED glass panel with rotating blurred cobalt/indigo/violet radial glow orbs."""

    def __init__(self, theme: str = "dark", radius: float = 26.0, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("GlassPanel")
        self._theme = theme
        self._radius = radius
        self._angle = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(900)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_step)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def shift_aura(self, delta: float = 35.0) -> None:
        """Smoothly rotate ambient glow orbs when a message is sent."""
        if self._anim.state() == QAbstractAnimation.State.Running:
            self._anim.stop()
        self._anim.setStartValue(self._angle)
        self._anim.setEndValue(self._angle + delta)
        self._anim.start()

    def _on_step(self, val: float) -> None:
        self._angle = float(val)
        self.update()

    def paintEvent(self, event: object) -> None:
        super().paintEvent(event)
        w = float(self.width())
        h = float(self.height())
        if w <= 4 or h <= 4:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(1.0, 1.0, w - 2.0, h - 2.0), self._radius, self._radius)
        painter.setClipPath(clip)

        cx, cy = w * 0.5, h * 0.5
        rad = math.radians(self._angle)
        alpha_scale = 1.0 if self._theme == "dark" else 0.52
        orbs = [
            (0.0, 0.32 * min(w, h), 0.44 * max(w, h), QColor(37, 99, 235, int(46 * alpha_scale))),
            (2.2, 0.34 * min(w, h), 0.48 * max(w, h), QColor(79, 70, 229, int(40 * alpha_scale))),
            (4.3, 0.25 * min(w, h), 0.36 * max(w, h), QColor(124, 58, 237, int(34 * alpha_scale))),
        ]
        painter.setPen(Qt.PenStyle.NoPen)
        for base_ang, dist, radius, color in orbs:
            ox = cx + math.cos(rad + base_ang) * dist
            oy = cy + math.sin(rad + base_ang) * dist * 0.72
            grad = QRadialGradient(QPointF(ox, oy), radius)
            grad.setColorAt(0.0, color)
            grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
            painter.setBrush(grad)
            painter.drawEllipse(QPointF(ox, oy), radius, radius)
        painter.end()


class LatencySparklineWidget(QWidget):
    """Live anti-aliased emerald socket latency sparkline for the TLS Inspector."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(48)
        self._samples: list[float] = [24.0, 20.0, 22.0, 15.0, 19.0, 13.0, 18.0, 14.0, 19.0, 15.0, 16.0]

    def push_sample(self, val: float) -> None:
        self._samples = [*self._samples[1:], float(max(6.0, min(36.0, val)))]
        self.update()

    def paintEvent(self, _event: object) -> None:
        w = float(self.width())
        h = float(self.height())
        if w <= 10 or len(self._samples) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self._samples)
        pts: list[QPointF] = []
        for i, v in enumerate(self._samples):
            x = (i / (n - 1)) * (w - 8.0) + 4.0
            y = h - ((v - 4.0) / 34.0) * (h - 10.0) - 5.0
            pts.append(QPointF(x, y))

        pen = QPen(QColor("#10B981"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPolyline(QPolygonF(pts))
        painter.end()
