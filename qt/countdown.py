# -*- coding: utf-8 -*-
"""课堂倒计时：液态玻璃大数字，纯点击设置时长/目标时间，可折叠设置区。"""
import datetime
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QPainter,
                          QPainterPath, QPen)
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

import core
import ui


class GlassDigits(QWidget):
    """半透明圆角玻璃面板里的大号倒计时数字。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = "00:00"
        self._color = ui.ACCENT
        self.setMinimumHeight(ui.sp(190))

    def set_text(self, text, color=None):
        self._text = str(text)
        if color:
            self._color = color
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(2, 2, self.width() - 4, self.height() - 4)
        path = QPainterPath()
        path.addRoundedRect(r, 26, 26)
        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0, QColor(28, 48, 68, 215))
        grad.setColorAt(1, QColor(18, 30, 44, 225))
        p.fillPath(path, grad)
        p.setPen(QPen(QColor(255, 255, 255, 170), 1.5))
        p.drawPath(path)

        size = int(min(96, self.height() * 0.52,
                       self.width() / max(4, len(self._text)) * 0.62))
        f = QFont(ui.FONT_FAMILY)
        f.setPointSizeF(max(28, size))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(self._color))
        p.drawText(self.rect(), Qt.AlignCenter, self._text)


class CountdownWindow(ui.Win):
    def __init__(self):
        super().__init__("倒计时", 720, 560)
        self._running = False
        self._left = 0.0
        self._end_at = 0.0
        self._minutes = self._saved_minutes()
        self._target = self._saved_target()
        self._use_time = False
        self._color = ui.ACCENT

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._tick)

        self.digits = GlassDigits()
        self.body.addWidget(self.digits, 1)

        self.state = ui.label("点 + / − 设时长，或切到目标时间", 10, False, ui.FAINT)
        self.state.setAlignment(Qt.AlignCenter)
        self.body.addWidget(self.state)

        self.fold_btn = ui.button("收起设置", w=104, h=ui.BTN_H - 14, size=9)
        self.fold_btn.clicked.connect(self._fold)
        self.body.addWidget(self.row(self.fold_btn, None, h=ui.BTN_H - 10))

        self.controls = QWidget()
        cl = QVBoxLayout(self.controls)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(ui.sp(6))

        # 模式切换（纯点击）
        self.dur_btn = ui.button("按时长", w=110, h=ui.BTN_H - 14, size=10)
        self.time_btn = ui.button("到时间点", w=110, h=ui.BTN_H - 14, size=10)
        self.dur_btn.setCheckable(True)
        self.time_btn.setCheckable(True)
        self.dur_btn.setChecked(True)
        self.dur_btn.clicked.connect(lambda: self._set_mode(False))
        self.time_btn.clicked.connect(lambda: self._set_mode(True))
        cl.addWidget(self.row(self.dur_btn, self.time_btn, None,
                              h=ui.BTN_H - 8))

        # 时长：± 按钮，不用键盘
        self.minute_lbl = ui.label("", 15, True, ui.INK)
        self.minute_lbl.setAlignment(Qt.AlignCenter)
        row = []
        for txt, delta in (("−5分", -5), ("−1分", -1),
                           ("+1分", 1), ("+5分", 5)):
            b = ui.button(txt, w=76, h=ui.BTN_H - 18, size=9)
            b.clicked.connect(lambda _=False, d=delta: self._add_minutes(d))
            row.append(b)
        self.dur_row = self.row(row[0], row[1], self.minute_lbl,
                                row[2], row[3], None, h=ui.BTN_H - 6)
        cl.addWidget(self.dur_row)

        # 目标时间：± 按钮，不用键盘
        self.target_lbl = ui.label("", 15, True, ui.INK)
        self.target_lbl.setAlignment(Qt.AlignCenter)
        row = []
        for txt, delta in (("−5分", -5), ("−1分", -1),
                           ("+1分", 1), ("+5分", 5)):
            b = ui.button(txt, w=76, h=ui.BTN_H - 18, size=9)
            b.clicked.connect(lambda _=False, d=delta: self._add_target(d))
            row.append(b)
        self.time_row = self.row(row[0], row[1], self.target_lbl,
                                 row[2], row[3], None, h=ui.BTN_H - 6)
        cl.addWidget(self.time_row)

        # 常用时长
        presets = []
        for m in (1, 5, 10, 15, 30, 45):
            b = ui.button("%d 分" % m, w=70, h=ui.BTN_H - 18, size=9)
            b.clicked.connect(lambda _=False, mm=m: self._preset(mm))
            presets.append(b)
        cl.addWidget(self.row(*presets, h=ui.BTN_H - 10))

        self.start_btn = ui.button("开始", primary=True, w=110,
                                   h=ui.BTN_H - 12, size=10)
        self.start_btn.clicked.connect(self._toggle)
        self.reset_btn = ui.button("重置", w=90, h=ui.BTN_H - 14, size=10)
        self.reset_btn.clicked.connect(self._reset)
        self.top_btn = ui.button("置顶", w=80, h=ui.BTN_H - 14, size=10)
        self.top_btn.setCheckable(True)
        self.top_btn.clicked.connect(self._apply_top)
        cl.addWidget(self.row(self.start_btn, self.reset_btn,
                              self.top_btn, None, h=ui.BTN_H))

        self.body.addWidget(self.controls)
        self._sync_mode()
        self._left = self._target_seconds()
        self._update_label()

    def _saved_minutes(self):
        try:
            return max(1, min(180, int(core.state_get("倒计时_分钟", 10) or 10)))
        except Exception:
            return 10

    def _saved_target(self):
        raw = str(core.state_get("倒计时_目标", "") or "")
        try:
            hh, mm = raw.split(":")
            return datetime.time(int(hh), int(mm))
        except Exception:
            return (datetime.datetime.now() +
                    datetime.timedelta(minutes=10)).time().replace(second=0,
                                                                  microsecond=0)

    def _target_seconds(self):
        if not self._use_time:
            return float(self._minutes * 60)
        now = datetime.datetime.now()
        target = now.replace(hour=self._target.hour, minute=self._target.minute,
                             second=0, microsecond=0)
        sec = (target - now).total_seconds()
        if sec <= 0:
            sec += 24 * 3600
        return sec

    def _set_mode(self, use_time):
        self._use_time = bool(use_time)
        self._sync_mode()
        if not self._running:
            self._left = self._target_seconds()
            self._update_label()

    def _sync_mode(self):
        self.dur_btn.setChecked(not self._use_time)
        self.time_btn.setChecked(self._use_time)
        self.dur_row.setVisible(not self._use_time)
        self.time_row.setVisible(self._use_time)
        self.minute_lbl.setText("%d 分钟" % self._minutes)
        self.target_lbl.setText(self._target.strftime("%H:%M"))
        self.state.setText("目标 %s" % self._target.strftime("%H:%M")
                           if self._use_time else "点 + / − 设时长")

    def _add_minutes(self, delta):
        self._minutes = max(1, min(180, self._minutes + delta))
        if not self._use_time and not self._running:
            self._left = self._target_seconds()
            self._update_label()
        self._sync_mode()

    def _add_target(self, delta):
        dt = datetime.datetime.combine(datetime.date.today(), self._target)
        dt += datetime.timedelta(minutes=delta)
        self._target = dt.time()
        if self._use_time and not self._running:
            self._left = self._target_seconds()
            self._update_label()
        self._sync_mode()

    def _preset(self, minutes):
        self._use_time = False
        self._minutes = minutes
        self._sync_mode()
        self._reset()
        self._start()

    def _fold(self):
        show = not self.controls.isVisible()
        self.controls.setVisible(show)
        self.fold_btn.setText("收起设置" if show else "展开设置")

    def _toggle(self):
        if self._running:
            self._pause()
        else:
            self._start()

    def _start(self):
        if self._running:
            return
        if self._left <= 0:
            self._left = self._target_seconds()
        if self._left <= 0:
            return
        self._running = True
        self._end_at = time.time() + self._left
        self._timer.start()
        self.start_btn.setText("暂停")
        self.state.setText(
            "倒计时到 %s" % self._target.strftime("%H:%M")
            if self._use_time else "倒计时中")
        try:
            core.state_set("倒计时_分钟", self._minutes)
            core.state_set("倒计时_目标", self._target.strftime("%H:%M"))
        except Exception:
            pass
        self._paint(ui.ACCENT)

    def _pause(self):
        if not self._running:
            return
        self._left = max(0.0, self._end_at - time.time())
        self._running = False
        self._timer.stop()
        self.start_btn.setText("继续")
        self.state.setText("已暂停")
        self._paint(ui.WARN)

    def _reset(self):
        self._running = False
        self._timer.stop()
        self._left = self._target_seconds()
        self.start_btn.setText("开始")
        self.state.setText(
            "目标 %s" % self._target.strftime("%H:%M")
            if self._use_time else "点 + / − 设时长")
        self._paint(ui.ACCENT)
        self._update_label()

    def _tick(self):
        if not self._running:
            return
        left = self._end_at - time.time()
        if left <= 0:
            self._running = False
            self._timer.stop()
            self._left = 0.0
            self.start_btn.setText("开始")
            self.state.setText("时间到")
            self._paint(ui.DANGER)
            self._update_label()
            try:
                from PySide6.QtWidgets import QApplication
                QApplication.beep()
            except Exception:
                pass
            return
        self._left = left
        self._update_label()

    def _update_label(self):
        sec = max(0, int(round(self._left)))
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        text = ("%d:%02d:%02d" % (h, m, s)) if h else ("%02d:%02d" % (m, s))
        self.digits.set_text(text, self._color)

    def _paint(self, color):
        self._color = color
        self._update_label()

    def _apply_top(self, *_a):
        want = bool(self.top_btn.isChecked())
        self.setWindowFlag(Qt.WindowStaysOnTopHint, want)
        self.show()

    def closeEvent(self, e):
        self._timer.stop()
        super().closeEvent(e)
