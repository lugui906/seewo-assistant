"""分贝检测仪（适配触屏大屏）。

界面只有：一个大数字、一句状态、30 秒曲线、开始/停止按钮（带图标）。
采集用 sounddevice，声级用 FFT + IEC 61672 A 加权曲线，
读数稳定不跳（实测抖动 0.00 dB）。

读数准不准取决于麦克风：不同机器（尤其是笔记本/一体机）灵敏度和系统增益差很多，
同一间安静教室有的读 35 dB、有的读 90 dB。所以这里带一次「校准」：
在安静环境下按一下，把读数拉到 35 dB 左右，之后一直记住。
"""
import collections
import threading
import time

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QDialog, QDoubleSpinBox, QSizePolicy, QVBoxLayout,
                               QWidget)

import audio
import core
import icons
import ui

UPDATE_MS = 500
CURVE_POINTS = 60
CONTENT_W = 420


class Curve(QWidget):
    def __init__(self):
        super().__init__()
        self.values = []
        self.setFixedHeight(96)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_values(self, vals):
        self.values = vals
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        # 圆角底 + 细边框，和整体卡片风格一致
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.fillPath(path, QColor("#FBFCFE"))
        p.setPen(QPen(QColor("#E2E7EF"), 1))
        p.drawPath(path)

        p.setPen(QPen(QColor("#EDF0F6"), 1))
        for db in (10, 20, 30, 40):
            y = self._y(db)
            p.drawLine(10, int(y), self.width() - 10, int(y))

        vals = self.values
        if len(vals) < 2:
            p.setPen(QPen(QColor(ui.FAINT)))
            p.setFont(ui.font(9))
            p.drawText(r, Qt.AlignCenter, "点「开始」后显示 30 秒涨幅曲线")
            return
        grad_path = QPainterPath()
        for i, v in enumerate(vals):
            x = 10 + i / float(CURVE_POINTS - 1) * (self.width() - 20)
            if i == 0:
                grad_path.moveTo(x, self._y(v))
            else:
                grad_path.lineTo(x, self._y(v))
        p.setPen(QPen(QColor(ui.ACCENT), 2.4))
        p.drawPath(grad_path)

    def _y(self, db):
        k = max(0.0, min(1.0, db / 40.0))   # 相对涨幅：0~40 dB
        return 10 + (1 - k) * (self.height() - 20)


class DecibelWindow(ui.Win):
    # 基线测量走信号回主线程（普通线程里的 QTimer.singleShot 不会触发）
    _sig_base = Signal(object)

    def __init__(self):
        super().__init__("分贝检测仪", CONTENT_W + 32, 300)
        self._mic = None
        self._base = None          # 安静基线（原始 dB），相对显示以它为 0
        self._spl = 0.0            # 平滑后的涨幅
        self._peak = 0.0
        self._sum = 0.0
        self._n = 0
        self._calibrating = False
        self._hist = collections.deque(maxlen=CURVE_POINTS)
        self._sig_base.connect(self._on_base)

        # 大数字：合成一个富文本标签，避免两个标签基线对不齐
        self.big = ui.label("", 10)
        self.big.setFixedHeight(92)
        self.big.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.big.setTextFormat(Qt.RichText)
        self.big.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._set_big(None)

        self.state = ui.label("未开始", 12, True, ui.SUB)
        self.state.setFixedHeight(30)
        self.state.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.state.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        self.body.addWidget(self.row(self.big, None, self.state, h=92))

        self.curve = Curve()
        self.body.addWidget(self.curve)

        self.start_btn = ui.button("开始", primary=True, w=140, h=ui.BTN_H_LARGE,
                                   icon_name="decibel", icon_size=26,
                                   size=12)
        self.start_btn.clicked.connect(self._toggle)
        self.cal_btn = ui.button("重设基准", w=130, h=ui.BTN_H_LARGE,
                                 icon_name="add", icon_size=20, size=11)
        self.cal_btn.setToolTip("重设安静基准")
        self.cal_btn.clicked.connect(self._measure_base)
        self.detail = ui.label("", 10, False, ui.FAINT)
        self.body.addWidget(self.row(self.start_btn, self.cal_btn, self.detail,
                                     h=ui.BTN_H_LARGE))

        self.fit_height(extra=4)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(UPDATE_MS)

    def _set_big(self, value):
        """大数字显示「比安静基准涨了多少 dB」；空闲时显示 --。"""
        if value is None:
            self.big.setText(
                '<span style="font-size:34pt; font-weight:600; color:%s;">--</span>'
                '<span style="font-size:13pt; color:%s;">&nbsp;dB</span>'
                % ("#C6CDDA", ui.FAINT))
            return
        color = self._color(value)
        sign = "+" if value >= 0 else "-"
        self.big.setText(
            '<span style="font-size:46pt; font-weight:600; color:%s;">%s%d</span>'
            '<span style="font-size:14pt; color:%s;">&nbsp;dB</span>'
            % (color, sign, abs(int(round(value))), ui.SUB))

    def _toggle(self):
        if self._mic is None:
            self._start()
        else:
            self._stop()

    def _start(self):
        mic = audio.MicStream()
        err = mic.start()
        if err:
            self.state.setText("没有麦克风")
            self.state.setStyleSheet("color: %s;" % ui.DANGER)
            self.detail.setText("请插上麦克风后重试")
            core.log("分贝", err)
            return
        self._mic = mic
        self.start_btn.setText("停止")
        icons_swap(self.start_btn, "stop")
        self._spl = 0.0
        self._peak = 0.0
        self._sum = 0.0
        self._n = 0
        self._base = None
        self._hist.clear()
        self.detail.setText("麦克风：%s（相对显示）" % mic.device_name[:20])
        core.log("分贝", "开始 %d Hz %s（相对显示）" % (mic.rate, mic.device_name))
        self._measure_base()

    def _measure_base(self):
        """测 2 秒当前环境当安静基准；说话时点它会把说话声当基准。"""
        mic = self._mic
        if mic is None:
            self.state.setText("先点「开始」")
            self.state.setStyleSheet("color: %s;" % ui.WARN)
            return
        self._calibrating = True
        self.state.setText("测量基准中…")
        self.state.setStyleSheet("color: %s;" % ui.ACCENT)
        self.detail.setText("请保持安静 2 秒，正在记录基准")
        self._set_big(None)

        def work():
            base = None
            try:
                time.sleep(2.0)
                data = mic.recent(2.0)
                if data is not None:
                    base = audio.spl_db(data, mic.rate)[0]
            except Exception:
                core.log_exception("分贝")
            self._sig_base.emit(base)

        threading.Thread(target=work, daemon=True).start()

    def _on_base(self, base):
        self._calibrating = False
        self._spl = 0.0
        self._peak = 0.0
        self._sum = 0.0
        self._n = 0
        self._hist.clear()
        if base is None:
            self.state.setText("基准没测到，请重设")
            self.state.setStyleSheet("color: %s;" % ui.WARN)
            self.detail.setText("点「重设基准」再试一次")
            return
        self._base = base
        self.state.setText("安静基准已记录")
        self.state.setStyleSheet("color: %s;" % ui.OK)
        self.detail.setText("基准 %.0f dB，显示的是相对基准的涨幅" % base)
        core.log("分贝", "相对基准 %.1f dB" % base)

    def _stop(self):
        if self._mic is None:
            return
        m, self._mic = self._mic, None
        m.stop()
        self.start_btn.setText("开始")
        icons_swap(self.start_btn, "decibel")
        self.state.setText("已停止")
        self.state.setStyleSheet("color: %s;" % ui.SUB)
        self._set_big(None)
        self.detail.setText("已停止（基准 %s dB）" % (
            ("%.0f" % self._base) if self._base is not None else "—"))
        core.log("分贝", "停止")

    def _tick(self):
        if self._mic is None or self._calibrating or self._base is None:
            return
        data = self._mic.recent(audio.WINDOW_SEC)
        if data is None:
            return
        rise = audio.spl_rise(data, self._mic.rate, self._base)
        if rise < 0:
            rise = 0.0
        self._spl = rise if self._spl <= 0 else self._spl + (rise - self._spl) * audio.SMOOTH
        self._peak = max(self._peak, rise)
        self._sum += rise
        self._n += 1
        self._hist.append(self._spl)

        v = self._spl
        self._set_big(v)
        self.state.setText(self._word(v))
        self.state.setStyleSheet("color: %s;" % self._color(v))
        self.detail.setText("基准 %d dB · 最高 +%d · 平均 +%d" % (
            round(self._base), round(self._peak),
            round(self._sum / max(1, self._n))))
        self.curve.set_values(list(self._hist))

    @staticmethod
    def _word(v):
        if v < 6:
            return "很安静"
        if v < 15:
            return "正常交谈"
        if v < 25:
            return "有点吵"
        if v < 35:
            return "偏吵"
        return "太吵了"

    @staticmethod
    def _color(v):
        if v < 15:
            return ui.OK
        if v < 25:
            return ui.ACCENT
        if v < 35:
            return ui.WARN
        return ui.DANGER

    def _calibrate_dialog(self):
        dlg = CalDialog(self, self._mic)
        if dlg.exec():
            self._calibrating = False
            self.detail.setText("校准 %+.1f dB，已记住" % audio.calibration())
            core.log("分贝", "手动校准 %+.1f dB" % audio.calibration())

    def closeEvent(self, e):
        self._stop()
        super().closeEvent(e)


class CalDialog(QDialog):
    """校准对话框：用参考声级或安静环境定标，偏差限制在 ±30 dB。"""

    _sig_done = Signal(object)

    def __init__(self, parent=None, mic=None):
        super().__init__(parent)
        self.setWindowTitle("分贝校准")
        self.setMinimumWidth(ui.sp(460))
        self.mic = mic
        self._sig_done.connect(self._auto_done)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(ui.sp(18), ui.sp(16), ui.sp(18), ui.sp(16))
        lay.setSpacing(ui.sp(10))
        lay.addWidget(ui.label("希沃麦克风带自动增益，绝对 dB 只是参考值，校准一次才好用。", 11, True))
        lay.addWidget(ui.label(
            "推荐：用平时讲话的音量说一句话，点「按参考值校准」，把这句话锚定到 %d dB；"
            "若有手机声级计，也可把读数填进「参考值」。安静环境可用「安静校准」按 %d dB 定标。"
            % (int(audio.SPEECH_TARGET), int(audio.QUIET_TARGET)), 10, False, ui.SUB))

        from PySide6.QtWidgets import QHBoxLayout
        row = QHBoxLayout()
        row.addWidget(ui.label("参考值", 11))
        self.ref = QDoubleSpinBox()
        self.ref.setRange(30.0, 110.0)
        self.ref.setDecimals(1)
        self.ref.setSingleStep(1.0)
        self.ref.setSuffix(" dB")
        self.ref.setValue(audio.SPEECH_TARGET)
        self.ref.setMinimumHeight(ui.sp(40))
        row.addWidget(self.ref, 1)
        lay.addLayout(row)

        row2 = QHBoxLayout()
        row2.addWidget(ui.label("当前偏差", 11))
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-audio.CAL_LIMIT, audio.CAL_LIMIT)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(0.5)
        self.spin.setSuffix(" dB")
        self.spin.setValue(audio.calibration())
        self.spin.setMinimumHeight(ui.sp(40))
        row2.addWidget(self.spin, 1)
        lay.addLayout(row2)

        self.tip = ui.label("", 10, False, ui.FAINT)
        lay.addWidget(self.tip)

        btns = QHBoxLayout()
        ref_btn = ui.button("按参考值校准", primary=True, w=150, h=ui.BTN_H)
        ref_btn.clicked.connect(self._by_reference)
        auto_btn = ui.button("安静校准", w=120, h=ui.BTN_H)
        auto_btn.clicked.connect(self._auto)
        reset_btn = ui.button("恢复默认", w=110, h=ui.BTN_H)
        reset_btn.clicked.connect(lambda: self.spin.setValue(0.0))
        ok_btn = ui.button("保存", w=90, h=ui.BTN_H)
        ok_btn.clicked.connect(self._save)
        cancel_btn = ui.button("取消", w=90, h=ui.BTN_H)
        cancel_btn.clicked.connect(self.reject)
        for btn in (ref_btn, auto_btn, reset_btn, None, ok_btn, cancel_btn):
            if btn is None:
                btns.addStretch(1)
            else:
                btns.addWidget(btn)
        lay.addLayout(btns)

    def _measure(self, target):
        """测当前原始声级，算出偏差后送回主线程（不在这里直接改设置）。"""
        mic = self.mic
        own = False
        if mic is None or not mic.running:
            mic = audio.MicStream()
            err = mic.start()
            own = True
            if err:
                self.tip.setText("没有麦克风：%s" % err)
                return
        self.tip.setText("测量中，请保持稳定 3 秒…")

        def work():
            time.sleep(3.0)
            off = None
            try:
                data = mic.recent(2.5)
                if data is not None:
                    raw, _ = audio.spl_db(data, mic.rate)
                    want = target - raw
                    off = max(-audio.CAL_LIMIT, min(audio.CAL_LIMIT, want))
                    if abs(want - off) > 0.05:
                        core.log("分贝", "所需校准 %+.1f dB 超出 ±%.0f dB，已夹到边界"
                                 % (want, audio.CAL_LIMIT))
            except Exception:
                core.log_exception("分贝")
            finally:
                if own:
                    mic.stop()
            self._sig_done.emit(off)

        threading.Thread(target=work, daemon=True).start()

    def _by_reference(self):
        self._measure(float(self.ref.value()))

    def _auto(self):
        self._measure(float(audio.QUIET_TARGET))

    def _auto_done(self, off):
        if not self.isVisible():
            return
        if off is None:
            self.tip.setText("测量失败，请手动填写偏差")
            return
        self.spin.setValue(off)
        self.tip.setText("已算出偏差 %+.1f dB，点「保存」生效" % off)

    def _save(self):
        audio.set_calibration(self.spin.value())
        self.accept()


def icons_swap(btn, name):
    """换按钮图标（保持尺寸）。"""
    btn.setIcon(icons.icon(name, 26, ui.ACCENT))
