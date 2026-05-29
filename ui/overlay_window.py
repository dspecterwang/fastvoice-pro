# -*- coding: utf-8 -*-
"""
语音输入浮窗 — 动态声纹波形 + 脉冲动画

v2.1 新增。录音时在屏幕顶部居中显示半透明浮窗，包含动态声纹波形。
不抢焦点、不影响活动窗口、全屏应用下可见。
"""

from __future__ import annotations

import logging
import random
from PyQt6.QtCore import (
    Qt, QPropertyAnimation, QSequentialAnimationGroup,
    QEasingCurve, pyqtProperty, QTimer,
)
from PyQt6.QtGui import (
    QPainter, QColor, QPainterPath, QPen, QLinearGradient,
)
from PyQt6.QtWidgets import QWidget, QApplication

logger = logging.getLogger(__name__)

# ── 视觉常量 ──────────────────────────────────────────────
_WINDOW_W = 140
_WINDOW_H = 38
_RADIUS = 12
_BG_COLOR = QColor(30, 30, 30, 215)
_BORDER_COLOR = QColor(255, 255, 255, 30)
_BAR_COUNT = 7
_BAR_W = 3
_BAR_GAP = 5
_BAR_MAX_H = 20
_BAR_COLOR = QColor(0, 200, 200)       # teal
_BAR_COLOR_DIM = QColor(0, 160, 160)
_SHADOW_COLOR = QColor(0, 0, 0, 100)


class VoiceOverlay(QWidget):

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._opacity = 1.0
        self._anim_running = False
        # 每根柱子的高度（周期性随机更新模拟声纹）
        self._bar_heights = [0.15] * _BAR_COUNT
        self._phase = 0.0   # 0..1 波形相位
        self._setup_window()
        self._setup_position()

    # ── 窗口属性 ────────────────────────────────────────

    def _setup_window(self):
        # Qt.Popup → macOS 底层创建 QNSPanel (非 NSWindow)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(_WINDOW_W, _WINDOW_H)

    def _apply_native_ns_panel(self):
        """NSNonactivatingPanelMask + FullScreenAuxiliary → 全屏 Space 可见"""
        try:
            from ctypes import c_void_p
            import objc
            win_id = int(self.winId())
            panel = objc.objc_object(c_void_p=win_id).window()
            if panel is None:
                return
            panel.setStyleMask_(128)           # NSBorderlessWindowMask | NSNonactivatingPanelMask
            panel.setLevel_(5)                  # NSFloatingWindowLevel
            panel.setCollectionBehavior_(1 | (1 << 17) | (1 << 4) | (1 << 3))
            panel.setIgnoresMouseEvents_(True)
            panel.setHasShadow_(False)
            panel.setOpaque_(False)
        except Exception:
            pass

    # ── 位置 ────────────────────────────────────────────

    def _setup_position(self):
        screen = QApplication.primaryScreen()
        if not screen:
            return
        center_x = screen.geometry().center().x()
        y = self._calculate_y(screen)
        self.move(center_x - _WINDOW_W // 2, y)

    @staticmethod
    def _calculate_y(screen) -> int:
        full_h = screen.geometry().height()
        avail_h = screen.availableGeometry().height()
        return 26 if (full_h - avail_h) > 30 else 6

    # ── 动画 ────────────────────────────────────────────

    def _build_animations(self):
        # 呼吸动画
        breathe = QPropertyAnimation(self, b"overlay_opacity")
        breathe.setDuration(1600)
        breathe.setStartValue(0.6)
        breathe.setEndValue(1.0)
        breathe.setEasingCurve(QEasingCurve.Type.InOutSine)
        breathe_back = QPropertyAnimation(self, b"overlay_opacity")
        breathe_back.setDuration(1600)
        breathe_back.setStartValue(1.0)
        breathe_back.setEndValue(0.6)
        breathe_back.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._anim_group = QSequentialAnimationGroup()
        self._anim_group.addAnimation(breathe)
        self._anim_group.addAnimation(breathe_back)
        self._anim_group.setLoopCount(-1)

    def _start_animations(self):
        if self._anim_running:
            return
        self._build_animations()
        self._anim_group.start()
        self._anim_running = True

    def _stop_animations(self):
        if not self._anim_running:
            return
        self._anim_running = False
        if hasattr(self, '_anim_group'):
            self._anim_group.stop()
        self._opacity = 1.0

    # ── 声纹数据更新 ────────────────────────────────────
    # 每 150ms 随机生成新波形，模拟声纹跳动

    def _start_waveform_timer(self):
        self._wave_timer = QTimer(self)
        self._wave_timer.timeout.connect(self._update_waveform)
        self._wave_timer.start(150)

    def _stop_waveform_timer(self):
        if hasattr(self, '_wave_timer') and self._wave_timer:
            self._wave_timer.stop()

    def _update_waveform(self):
        """随机更新柱子高度，模拟声纹跳动"""
        self._phase = (self._phase + 0.15) % 1.0
        for i in range(_BAR_COUNT):
            # 中心高、两边低 的包络 + 随机抖动
            center_dist = abs(i - _BAR_COUNT // 2)
            base = max(0.2, 1.0 - center_dist * 0.22)
            jitter = random.uniform(-0.3, 0.3)
            self._bar_heights[i] = max(0.08, min(1.0, base + jitter))
        self.update()

    # ── 动画属性 ─────────────────────────────────────────

    def get_overlay_opacity(self) -> float:
        return self._opacity

    def set_overlay_opacity(self, value: float):
        self._opacity = value
        self.update()

    overlay_opacity = pyqtProperty(float, get_overlay_opacity, set_overlay_opacity)

    # ── 公开 API ─────────────────────────────────────────

    def show_animated(self):
        QTimer.singleShot(0, self._do_show)

    def _do_show(self):
        self._setup_position()
        self.show()
        self._apply_native_ns_panel()
        # 延迟加固：Qt 可能在事件循环处理完 show 后覆盖 styleMask
        QTimer.singleShot(50, self._reapply_if_visible)
        self._start_animations()
        self._start_waveform_timer()
        logger.debug("VoiceOverlay shown")

    def _reapply_if_visible(self):
        if self.isVisible():
            self._apply_native_ns_panel()

    def hide_overlay(self):
        QTimer.singleShot(0, self._do_hide)

    def _do_hide(self):
        self._stop_waveform_timer()
        self._stop_animations()
        self.hide()
        logger.debug("VoiceOverlay hidden")
        logger.debug("VoiceOverlay hidden")

    # ── 绘制 ────────────────────────────────────────────

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        # 阴影
        shadow_path = QPainterPath()
        shadow_path.addRoundedRect(2, 2, w - 4, h - 4, _RADIUS, _RADIUS)
        p.fillPath(shadow_path, _SHADOW_COLOR)

        # 背景
        bg_path = QPainterPath()
        bg_path.addRoundedRect(0, 0, w, h, _RADIUS, _RADIUS)
        p.setOpacity(self._opacity)
        p.fillPath(bg_path, _BG_COLOR)

        # 边框
        p.setPen(QPen(_BORDER_COLOR, 1))
        p.drawRoundedRect(0, 0, w - 1, h - 1, _RADIUS, _RADIUS)

        # 声纹柱子
        total_w = _BAR_COUNT * _BAR_W + (_BAR_COUNT - 1) * _BAR_GAP
        start_x = (w - total_w) // 2
        center_y = h // 2

        for i in range(_BAR_COUNT):
            bar_h = int(_BAR_MAX_H * self._bar_heights[i])
            if bar_h < 4:
                bar_h = 4
            bar_x = start_x + i * (_BAR_W + _BAR_GAP)
            bar_y = center_y - bar_h // 2

            # 渐变色：中心亮、两边暗
            color = _BAR_COLOR if abs(i - _BAR_COUNT // 2) <= 1 else _BAR_COLOR_DIM
            bar_path = QPainterPath()
            bar_path.addRoundedRect(bar_x, bar_y, _BAR_W, bar_h, 1.5, 1.5)
            p.setOpacity(self._opacity * (0.7 + 0.3 * self._bar_heights[i]))
            p.fillPath(bar_path, color)

        p.end()
