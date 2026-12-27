"""右上角悬浮球：AI 判定的违纪人数 + 日期 + 秒级时间（半透明圆角）。"""
import datetime

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

import ui


class Badge(QWidget):
    def __init__(self, on_click=None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._on_click = on_click
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点击隐藏并最小化 TS SPARK 窗口")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(ui.sp(16), ui.sp(10), ui.sp(16), ui.sp(10))
        lay.setSpacing(ui.sp(1))

        self.count_lbl = QLabel("疑似 0 人")
        self.count_lbl.setFont(ui.font(18, True))
        self.count_lbl.setStyleSheet("color: #FFFFFF; background: transparent;")
        self.count_lbl.setAlignment(Qt.AlignCenter)
        self.time_lbl = QLabel("--:--:--")
        self.time_lbl.setFont(ui.font(13, True))
        self.time_lbl.setStyleSheet("color: #8FD3FF; background: transparent;")
        self.time_lbl.setAlignment(Qt.AlignCenter)
        self.date_lbl = QLabel("----/--/--")
        self.date_lbl.setFont(ui.font(10))
        self.date_lbl.setStyleSheet("color: #B8C6D6; background: transparent;")
        self.date_lbl.setAlignment(Qt.AlignCenter)
        for w in (self.count_lbl, self.time_lbl, self.date_lbl):
            lay.addWidget(w)

        self._n = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)
        self._tick()
        self._place()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        path = QPainterPath()
        path.addRoundedRect(r, 16, 16)
        p.fillPath(path, QColor(18, 30, 42, 205))
        p.setPen(QPen(QColor(143, 211, 255, 150), 1.2))
        p.drawPath(path)

    def _place(self):
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        self.move(scr.right() - self.width() - ui.sp(12), scr.top() + ui.sp(12))

    def _tick(self):
        now = datetime.datetime.now()
        self.time_lbl.setText(now.strftime("%H:%M:%S"))
        self.date_lbl.setText(now.strftime("%Y/%m/%d"))
        self._place()

    def set_count(self, n):
        self._n = max(0, int(n))
        self.count_lbl.setText("疑似 %d 人" % self._n)
        self._place()

    def mousePressEvent(self, e):
        if self._on_click is not None:
            try:
                self._on_click()
            except Exception:
                pass
        super().mousePressEvent(e)

    def closeEvent(self, e):
        self._timer.stop()
        super().closeEvent(e)
