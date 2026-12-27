"""行为提醒大窗口：临时弹出一个大窗口，大图标 + 「XXX同学，不要XXX」。

关掉的方式：
- 右上角 ×、底部「关闭」按钮、点窗口任意位置：**手动关**，同时清空排队中的其它提醒；
- 10 秒没操作：自动关，然后显示下一条。
同一个人同一句话 60 秒内只弹一次，避免关掉又马上弹出来。
"""
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
                               QWidget)

import icons
import ui

SHOW_MS = 10000         # 每条提醒显示多久
GAP_MS = 250            # 自动切下一条的间隔
DEDUP_SEC = 60          # 同一句话多久内不重复弹
MAX_QUEUE = 8


class AlertWindow(QWidget):
    closed = Signal(bool)          # True = 手动关（要清队列）

    def __init__(self, title, phrase, color=None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._manual = False
        color = color or ui.DANGER

        k = ui.sf()
        w, h = int(940 * k), int(470 * k)
        scr = QGuiApplication.primaryScreen().availableGeometry()
        w = min(w, int(scr.width() * 0.88))
        h = min(h, int(scr.height() * 0.74))
        self.resize(w, h)
        self.move(scr.center().x() - w // 2, scr.center().y() - h // 2)
        self.setStyleSheet("background: #FFF6F4;")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(ui.sp(24), ui.sp(16), ui.sp(24), ui.sp(18))
        lay.setSpacing(ui.sp(10))

        # 右上角 ×
        bar = QHBoxLayout()
        bar.addStretch(1)
        close_btn = QPushButton("×")
        close_btn.setFixedSize(ui.sp(46), ui.sp(46))
        close_btn.setFont(ui.font(20, True))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet("color: %s; border: none; background: transparent;" % ui.SUB)
        close_btn.clicked.connect(self._close_manual)
        bar.addWidget(close_btn)
        lay.addLayout(bar)

        lay.addStretch(1)

        pic = QLabel()
        pic.setPixmap(icons.pixmap("alert", int(120 * k), color))
        pic.setAlignment(Qt.AlignCenter)
        lay.addWidget(pic)

        head = QLabel(title)
        head.setFont(ui.font(15, True))
        head.setStyleSheet("color: %s;" % ui.SUB)
        head.setAlignment(Qt.AlignCenter)
        lay.addWidget(head)

        body = QLabel(phrase)
        body.setFont(ui.font(30, True))
        body.setStyleSheet("color: %s;" % color)
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignCenter)
        lay.addWidget(body)

        lay.addStretch(1)

        # 底部明显的关闭按钮
        foot = QHBoxLayout()
        foot.addStretch(1)
        ok = QPushButton("关闭")
        ok.setMinimumSize(ui.sp(180), ui.sp(54))
        ok.setFont(ui.font(14, True))
        ok.setCursor(Qt.PointingHandCursor)
        ok.setStyleSheet(
            "QPushButton { color: %s; background: transparent; border: 1px solid %s;"
            " border-radius: 8px; }" % (ui.SUB, ui.BORDER))
        ok.clicked.connect(self._close_manual)
        foot.addWidget(ok)
        foot.addStretch(1)
        lay.addLayout(foot)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        self._timer.start(SHOW_MS)

    def _close_manual(self):
        self._manual = True
        self.close()

    def mousePressEvent(self, e):
        self._close_manual()

    def closeEvent(self, e):
        self.closed.emit(self._manual)
        super().closeEvent(e)


class AlertQueue:
    """同一时刻只显示一条，其余排队；手动关会清空队列。"""

    def __init__(self):
        self._queue = []
        self._current = None
        self._seen = {}

    def show(self, title, phrase, color=None):
        now = time.time()
        key = (title, phrase)
        if now - self._seen.get(key, 0) < DEDUP_SEC:
            return                         # 60 秒内同一句话不重复弹
        self._seen[key] = now
        self._queue.append((title, phrase, color))
        del self._queue[:-MAX_QUEUE]       # 队列太长就丢最旧的
        self._next()

    def clear(self):
        self._queue.clear()

    def _next(self):
        if self._current is not None or not self._queue:
            return
        title, phrase, color = self._queue.pop(0)
        w = AlertWindow(title, phrase, color)
        self._current = w
        w.closed.connect(self._on_closed)
        w.show()
        w.raise_()
        w.activateWindow()

    def _on_closed(self, manual):
        self._current = None
        if manual:
            self.clear()                   # 手动关：剩下的不再弹出
            return
        QTimer.singleShot(GAP_MS, self._next)
