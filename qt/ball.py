"""AI 小助手：常驻系统托盘（不在溢出区里藏起来），面板只有键盘 / 录音两个按钮。

设计取舍：
- 不做屏幕上的悬浮球了。悬浮球挡课件、每次上课都要挪，改成托盘图标常驻，
  并且主动把图标「提升」到任务栏可见区（不躲在 ^ 小箭头里）。
- 面板不显示对话历史，回答全文单独开一个窗口看 —— 面板因此可以一直很小。
- 回答全文同时自动复制到剪贴板，习惯粘贴的老师不用额外操作。
"""
import os
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLineEdit, QMenu,
                               QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget)

import audio
import core
import icons
import services
import ui

TRAY_TIP = "TS SPARK"

# 告诉 AI：只是打开某个程序时，用命令行启动，别用图形自动化去点
LAUNCH_HINT = ("补充说明：如果我的要求只是打开某个程序或APP，请直接用命令行方式启动"
               "（例如 start、explorer、cmd /c start），不要用图形界面自动化去点按钮。")


# ---------------- 托盘图标 ----------------

def tray_icon():
    """代码画一个「对话气泡 + 星」的托盘图标，深浅任务栏都看得清。"""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    # 蓝色圆底
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#3F72F0"))
    p.drawEllipse(2, 2, 60, 60)
    # 白色气泡
    bubble = QPainterPath()
    bubble.addRoundedRect(14, 16, 36, 26, 8, 8)
    p.fillPath(bubble, QColor("#FFFFFF"))
    tri = QPainterPath()
    tri.moveTo(22, 40)
    tri.lineTo(22, 50)
    tri.lineTo(32, 41)
    tri.closeSubpath()
    p.fillPath(tri, QColor("#FFFFFF"))
    # 三个点
    p.setBrush(QColor("#3F72F0"))
    for i in range(3):
        p.drawEllipse(20 + i * 8, 27, 5, 5)
    p.end()
    return QIcon(pm)


def promote_tray_icon(exe_path, tooltip, tries=24, delay=0.5):
    """把托盘图标从「^ 溢出区」提升到任务栏可见区。

    Win11 把新托盘图标默认塞进溢出区。图标对应的设置项写在
    HKCU\\Control Panel\\NotifyIconSettings\\<id> 下，键里有 ExecutablePath
    和 InitialTooltip；把它拎出来 + 写 IsPromoted=1 就是「在任务栏显示」。
    这台机器上实测：设置后重新显示一次图标即可生效，不需要重启 explorer。
    """
    import time
    import winreg

    key_root = r"Control Panel\NotifyIconSettings"
    exe_low = (exe_path or "").lower()
    for _ in range(tries):
        matched = []
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_root, 0, winreg.KEY_READ)
            count = winreg.QueryInfoKey(root)[0]
            for i in range(count):
                sub_name = winreg.EnumKey(root, i)
                try:
                    with winreg.OpenKey(root, sub_name, 0, winreg.KEY_READ) as sub:
                        try:
                            path = str(winreg.QueryValueEx(sub, "ExecutablePath")[0])
                        except Exception:
                            path = ""
                        try:
                            init = str(winreg.QueryValueEx(sub, "InitialTooltip")[0])
                        except Exception:
                            init = ""
                        try:
                            promoted = winreg.QueryValueEx(sub, "IsPromoted")[0]
                        except Exception:
                            promoted = 0
                except Exception:
                    continue
                if exe_low and path.lower() != exe_low:
                    continue
                # 系统生成的 InitialTooltip 经常是空的，只有非空时才拿它做二次校验，
                # 否则会把唯一匹配项跳掉（之前"没能提升托盘图标"就是这么来的）。
                if tooltip and init and tooltip not in init:
                    continue
                matched.append((sub_name, promoted))
            root.Close()
        except Exception:
            matched = []

        if matched:
            changed = False
            for sub_name, promoted in matched:
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                        key_root + "\\" + sub_name, 0,
                                        winreg.KEY_SET_VALUE) as sub:
                        if not promoted:
                            winreg.SetValueEx(sub, "IsPromoted", 0, winreg.REG_DWORD, 1)
                            changed = True
                except Exception:
                    pass
            if changed:
                core.log("助手", "托盘图标已提升到任务栏可见区")
            return True
    core.log("助手", "没能提升托盘图标（可能系统未生成设置项）")
    return False


def set_autostart(exe, args, enabled=True):
    """写/删开机自启（当前用户）。"""
    import winreg
    name = "SeewoAssistantAI"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                cmd = '"%s"' % exe + ((" " + args) if args else "")
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, cmd)
                core.log("助手", "已登记开机自启：" + cmd)
            else:
                try:
                    winreg.DeleteValue(k, name)
                except Exception:
                    pass
        return True
    except Exception as e:
        core.log("助手", "开机自启设置失败：%s" % e)
        return False


def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, "SeewoAssistantAI")
            return True
    except Exception:
        return False


def ensure_autostart(expected_exe, expected_args="ball"):
    """校验「AI 助手」开机自启项，不对就改写。

    为什么要自愈：MSI 装完它应该是好的，但实测出现过值为空的情况
    （键存在、值是空字符串，等于没启动）。托盘每次启动都核对一遍，
    值缺失/为空/指向别的路径都纠正回来，比指望安装包一次写对更可靠。
    返回 (是否原本正确, 当前值)。
    """
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    want = '"%s"' % expected_exe + ((" " + expected_args) if expected_args else "")
    cur = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ) as k:
            cur = str(winreg.QueryValueEx(k, "SeewoAssistantAI")[0])
    except Exception:
        cur = None

    ok = bool(cur) and cur.strip().lower() == want.strip().lower()
    if ok:
        return True, cur
    if set_autostart(expected_exe, expected_args, True):
        core.log("助手", "自启项已自愈：%s（原值「%s」）" % (want, cur or "缺失"))
        return False, want
    return False, cur


# ---------------- 后台问答 ----------------

class _AskThread(QThread):
    delta = Signal(str)
    retry = Signal(int)
    done = Signal(bool, str)

    def __init__(self, text):
        super().__init__()
        self.text = text
        self.t0 = time.time()     # 开始时间
        self.last = self.t0       # 最后一次有动静的时间
        self.abandoned = False    # 面板已放弃（超时/用户点停止）
        self.received = []

    def run(self):
        # 面板问答是随手问一句，不该让人等半小时
        out, err = services.aaim_chat(self.text, on_delta=self._on_delta,
                                      timeout=240, idle=90,
                                      on_retry=self._on_retry)
        if self.abandoned:
            return
        if out is None:
            self.done.emit(False, err or "没有回答")
        else:
            self.done.emit(True, out)

    def _on_retry(self, attempt):
        self.last = time.time()
        if self.abandoned:
            return
        try:
            self.retry.emit(attempt)
        except Exception:
            pass

    def _on_delta(self, s):
        self.last = time.time()
        if self.abandoned:
            return
        try:
            self.delta.emit(s)
        except Exception:
            pass


# ---------------- 回答全文窗口 ----------------

class AnswerWindow(ui.Win):
    """显示 AI 的完整回答，可选中复制。"""

    def __init__(self, question="", answer=""):
        super().__init__("AI 回答", 640, 480)
        if question:
            q = ui.label("问：" + " ".join(question.split())[:120], 10.5, False, ui.SUB)
            q.setWordWrap(True)
            self.body.addWidget(q)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(ui.font(11.5))
        self.text.setPlainText(answer)
        self.body.addWidget(self.text, 1)

        row = self.body
        copy_btn = ui.button("复制全文", w=140, h=ui.BTN_H)
        copy_btn.clicked.connect(self._copy)
        close_btn = ui.button("关闭", w=120, h=ui.BTN_H)
        close_btn.clicked.connect(self.close)
        row.addWidget(self.row(copy_btn, None, close_btn, h=ui.BTN_H))

    def _copy(self):
        try:
            QApplication.clipboard().setText(self.text.toPlainText())
        except Exception:
            pass


# ---------------- 小面板 ----------------

class Panel(QWidget):
    """只有两个按钮的小面板；有回答后多出一个「看全文」。"""

    # 识别结果必须走信号回主线程：QTimer.singleShot 在普通线程里不生效，
    # 之前就是这样，识别完成后界面永远停在"正在识别…"，看着像卡死。
    _asr_done = Signal(str, str, int)

    def __init__(self, host):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.host = host
        self._mic = None
        self._buf = None
        self._recording = False
        self._thread = None
        self._answer = ""
        self._question = ""
        self._wait_timer = QTimer(self)
        self._wait_timer.setInterval(1000)
        self._wait_timer.timeout.connect(self._tick_wait)
        self.waiting = False
        self._retry_n = 0
        # 语音识别状态：超时要能自己收尾，用户也要能取消，否则界面就"卡死"了
        self._asr_timer = QTimer(self)
        self._asr_timer.setInterval(1000)
        self._asr_timer.timeout.connect(self._tick_asr)
        self._asr_t0 = 0.0
        self._asr_token = 0
        self._rec_timer = QTimer(self)
        self._rec_timer.setInterval(1000)
        self._rec_timer.timeout.connect(self._tick_rec)
        self._rec_t0 = 0.0
        self._rec_max_s = 60
        self._asr_done.connect(self._after_asr)

        m = ui.sp(10)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.sheet = QWidget()
        self.sheet.setObjectName("sheet")
        self.sheet.setStyleSheet(
            "QWidget#sheet { background: #FFFFFF; border: 1px solid #C9D1E0;"
            " border-radius: 12px; }")
        outer.addWidget(self.sheet)

        lay = QVBoxLayout(self.sheet)
        lay.setContentsMargins(m, m, m, m)
        lay.setSpacing(ui.sp(8))

        row = QHBoxLayout()
        row.setSpacing(ui.sp(8))
        bw = ui.sp(128)
        self.kb_btn = ui.button("键盘", primary=True, h=ui.BTN_H,
                                icon_name="keyboard", icon_size=24, size=12)
        self.kb_btn.setFixedWidth(bw)
        self.kb_btn.clicked.connect(self._toggle_keyboard)
        row.addWidget(self.kb_btn)
        self.rec_btn = ui.button("录音", h=ui.BTN_H,
                                 icon_name="mic", icon_size=24, size=12)
        self.rec_btn.setFixedWidth(bw)
        self.rec_btn.clicked.connect(self._toggle_record)
        row.addWidget(self.rec_btn)
        lay.addLayout(row)

        self.input = QLineEdit()
        self.input.setPlaceholderText("输入问题，回车发送")
        self.input.setMinimumHeight(ui.sp(ui.BTN_H))
        self.input.setVisible(False)
        self.input.returnPressed.connect(self._send)
        lay.addWidget(self.input)

        # 状态 + 看全文：默认隐藏，避免面板一开始就很大
        self.status_row = QWidget()
        srow = QHBoxLayout(self.status_row)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.setSpacing(ui.sp(8))
        self.status = QLineEdit()
        self.status.setReadOnly(True)
        self.status.setFrame(False)
        self.status.setMinimumHeight(ui.sp(28))
        self.status.setStyleSheet(
            "QLineEdit { background: transparent; color: %s; font-size: 10pt; }" % ui.SUB)
        srow.addWidget(self.status, 1)
        self.view_btn = ui.button("看全文", w=86, h=ui.sp(30), size=10)
        self.view_btn.clicked.connect(self._on_view_clicked)
        srow.addWidget(self.view_btn)
        self.status_row.setVisible(False)
        lay.addWidget(self.status_row)

        self.setFixedWidth(ui.sp(292))
        self.setFixedHeight(m + ui.sp(ui.BTN_H) + m)

    # ---- 位置 ----
    def place_near_tray(self):
        # host 是 QObject（托盘宿主），没有 screen()；必须用面板自己的屏幕
        scr = self.screen()
        if scr is None:
            from PySide6.QtGui import QGuiApplication
            scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        scr = scr.availableGeometry()
        x = scr.right() - self.width() - ui.sp(16)
        y = scr.bottom() - self.height() - ui.sp(16)
        self.move(max(scr.left(), x), max(scr.top(), y))

    def _relayout(self):
        m = ui.sp(10)
        h = m + ui.sp(ui.BTN_H) + m
        if self.input.isVisible():
            h += ui.sp(ui.BTN_H) + ui.sp(8)
        if self.status_row.isVisible():
            h += ui.sp(30) + ui.sp(8)
        self.setFixedHeight(h)
        self.place_near_tray()

    # ---- 键盘 ----
    def _toggle_keyboard(self):
        show = not self.input.isVisible()
        self.input.setVisible(show)
        if show:
            self.input.setFocus()
        self._relayout()

    def _send(self):
        text = self.input.text().strip()
        if not text or self._thread is not None:
            return
        self.input.clear()
        self.input.setVisible(False)
        self._question = text
        self._answer = ""
        self._set_status("AI 正在回答…", ui.SUB, show_view=False)
        self._set_waiting_ui(True)

        t = _AskThread(text)
        t.done.connect(lambda ok, msg, th=t: self._on_answer(ok, msg, th))
        t.retry.connect(self._on_retry_ask)
        self._thread = t
        self._wait_timer.start()
        t.start()

    def _on_retry_ask(self, attempt):
        """模型只思考没给正文时的可见提示，否则用户以为卡死了。"""
        if self._thread is None:
            return
        self._retry_n = attempt
        self.status.setText("AI 没给出内容，重试 %d/3…" % attempt)
        self.status.setToolTip("模型这一轮只思考没给正文，正在重试（第 %d 次）" % attempt)

    def _set_waiting_ui(self, waiting):
        """等待中：主按钮禁用，状态行右侧按钮变成「停止」。"""
        if waiting:
            self._retry_n = 0
        self.kb_btn.setEnabled(not waiting)
        self.rec_btn.setEnabled(not waiting)
        self.waiting = bool(waiting)
        self.host.set_busy(bool(waiting))
        self.view_btn.setText("停止" if waiting else "看全文")
        self.view_btn.setToolTip("不再等这次回答" if waiting else "看完整回答")
        self.view_btn.setVisible(bool(waiting or self._answer))
        self.status_row.setVisible(bool(waiting or self.status.text()))
        self._relayout()

    def _tick_wait(self):
        t = self._thread
        if t is None:
            self._wait_timer.stop()
            return
        el = time.time() - t.t0
        idle = time.time() - t.last
        # 兜底：Aaim 有时只发心跳迟迟不给正文（工具卡住/模型卡住），
        # 不能让人对着「正在回答…」干等。
        #   90 秒没正文 → 提示还在处理，但仍可等
        #   180 秒没正文 或 5 分钟没答完 → 放弃，恢复界面
        if idle >= 180:
            self._abandon("AI 3 分钟没输出，已停止等待", el)
            return
        if el >= 300:
            self._abandon("AI 5 分钟没答完，已停止等待", el)
            return
        if self._retry_n:
            self.status.setText("AI 没给出内容，重试 %d/3… %d 秒" % (self._retry_n, int(el)))
            self.status.setToolTip("模型只思考没给正文，正在第 %d 次重试" % self._retry_n)
            return
        if idle >= 90:
            self.status.setText("AI 仍在处理 %d 秒…" % int(el))
            self.status.setToolTip("AI 已 %d 秒没有输出正文，可能在做较长任务；点「停止」可放弃" % int(idle))
            return
        self.status.setText("AI 正在回答… %d 秒" % int(el))
        self.status.setToolTip("AI 正在回答，已等 %d 秒；点「停止」可放弃" % int(el))

    def _abandon(self, msg, el=0):
        """放弃当前请求：恢复界面，旧线程的结果直接丢掉。"""
        t, self._thread = self._thread, None
        self._wait_timer.stop()
        if t is not None:
            t.abandoned = True
            try:
                t.terminate()
                t.wait(1500)
            except Exception:
                pass
        self._set_waiting_ui(False)
        self.host.set_busy(False)
        self._set_status(msg, ui.DANGER, show_view=False)
        core.log("助手", "%s（已等 %.0f 秒）" % (msg, el))

    def _on_view_clicked(self):
        if self.waiting:
            self._abandon("已停止等待", time.time() - (self._thread.t0 if self._thread else time.time()))
            return
        self.show_answer()

    def _on_answer(self, ok, msg, th=None):
        # 已被放弃/超时的旧线程，结果不认
        if th is not None and th is not self._thread:
            return
        self._thread = None
        self._wait_timer.stop()
        self.host.set_busy(False)
        self._set_waiting_ui(False)
        if not ok:
            self._set_status("失败：" + msg[:40], ui.DANGER, show_view=False)
            core.log("助手", "失败：" + msg)
            return
        self._answer = msg
        try:
            QApplication.clipboard().setText(msg)
        except Exception:
            pass
        self._set_status("已复制到剪贴板", ui.OK, show_view=True)
        core.log("助手", "已回答（%d 字），可「看全文」" % len(msg))

    def _set_status(self, text, color=ui.SUB, show_view=False):
        self.status.setText(text)
        self.status.setStyleSheet(
            "QLineEdit { background: transparent; color: %s; font-size: 10pt; }" % color)
        self.status.setToolTip(text)
        waiting = bool(getattr(self, "waiting", False))
        self.view_btn.setVisible(bool(waiting or (show_view and self._answer)))
        self.status_row.setVisible(bool(text) or waiting)
        self._relayout()

    def show_answer(self):
        if not self._answer:
            return
        self.host.show_answer(self._question, self._answer)

    # ---- 录音 ----
    def _toggle_record(self):
        if self._asr_timer.isActive():
            self._cancel_asr()
            return
        if self._recording:
            self._stop_record()
        else:
            self._start_record()

    def _start_record(self):
        mic = audio.MicStream(keep_sec=60)
        err = mic.start()
        if err:
            self._set_status(err[:36], ui.DANGER)
            return
        self._mic = mic
        self._recording = True
        self._rec_t0 = time.time()
        self.rec_btn.setText("结束")
        self.rec_btn.setIcon(icons.icon("stop", ui.sp(24), ui.ACCENT))
        self.host.set_busy(True)
        self._rec_timer.start()
        self._set_status("正在录音…0 秒（说完点「结束」）", ui.DANGER)

    def _tick_rec(self):
        """录音计时 + 60 秒自动收尾：以前没有上限，说太久会传到超时。"""
        if not self._recording:
            self._rec_timer.stop()
            return
        el = time.time() - self._rec_t0
        if el >= self._rec_max_s:
            self._set_status("已录满 %d 秒，正在识别…" % self._rec_max_s, ui.ACCENT)
            self._stop_record()
            return
        self._set_status("正在录音…%d 秒（说完点「结束」）" % int(el), ui.DANGER)

    def _stop_record(self):
        if not self._recording:
            return
        self._recording = False
        self._rec_timer.stop()
        mic, self._mic = self._mic, None
        data = mic.all() if mic else None
        rate = mic.rate if mic else 48000
        if mic:
            mic.stop()
        self.rec_btn.setText("录音")
        self.rec_btn.setIcon(icons.icon("mic", ui.sp(24), ui.ACCENT))
        self.host.set_busy(False)
        if data is None or len(data) < rate * 0.5:
            self._set_status("录音太短，请说完整一句", ui.WARN)
            return
        # 剪静音 + 降到 16k：体积小、识别快，也不会把哑音整段传上去
        wav, secs = audio.prepare_wav(data, rate)
        if not wav or secs < 0.4:
            self._set_status("没听到声音，请靠近麦克风再说一次", ui.WARN)
            return
        core.log("助手", "语音 %.1f 秒，%d KB，开始识别" % (secs, len(wav) // 1024))
        self._asr_token += 1
        token = self._asr_token
        self._asr_t0 = time.time()
        self.rec_btn.setText("取消")
        self.rec_btn.setIcon(icons.icon("stop", ui.sp(24), ui.ACCENT))
        self._asr_timer.start()
        self._set_status("正在识别…0 秒", ui.ACCENT)

        def work():
            text, err = services.asr(wav, timeout=45)
            # 回到主线程再动界面（后台线程直接改 UI 会让 Qt 崩）
            self._asr_done.emit(text or "", err or "", token)

        threading.Thread(target=work, daemon=True).start()

    def _tick_asr(self):
        el = time.time() - self._asr_t0
        if el > 50:
            # 兜底：服务端不回应也不能一直等，45 秒超时基本会先回来
            self._cancel_asr("识别超时，请再说一次")
            return
        self._set_status("正在识别…%d 秒（点「取消」可放弃）" % int(el), ui.ACCENT)

    def _cancel_asr(self, msg="已取消识别"):
        self._asr_token += 1          # 让在飞的结果作废
        self._asr_timer.stop()
        self.rec_btn.setText("录音")
        self.rec_btn.setIcon(icons.icon("mic", ui.sp(24), ui.ACCENT))
        self.host.set_busy(False)
        self._set_status(msg, ui.WARN)
        core.log("助手", msg)

    def _after_asr(self, text, err, token=None):
        if token is not None and token != self._asr_token:
            return                     # 已经取消了，结果丢掉
        self._asr_timer.stop()
        self.rec_btn.setText("录音")
        self.rec_btn.setIcon(icons.icon("mic", ui.sp(24), ui.ACCENT))
        if not text:
            self._set_status(err or "识别失败", ui.DANGER)
            return
        self._question = text
        self._set_status("已识别，正在提问…", ui.ACCENT)
        self._ask(text)

    def _ask(self, text):
        if self._thread is not None:
            return
        self._answer = ""
        self._set_waiting_ui(True)
        self._set_status("AI 正在回答…", ui.SUB, show_view=False)
        t = _AskThread(text)
        t.done.connect(lambda ok, msg, th=t: self._on_answer(ok, msg, th))
        t.retry.connect(self._on_retry_ask)
        self._thread = t
        self._wait_timer.start()
        t.start()

    def closeEvent(self, e):
        if self._mic is not None:
            try:
                self._mic.stop()
            except Exception:
                pass
            self._mic = None
        super().closeEvent(e)
