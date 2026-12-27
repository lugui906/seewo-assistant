"""总入口：希沃助手（Qt 版，适配触屏大屏）。"""
import os
import subprocess
import sys


def _res_dir():
    """资源目录（兼容 PyInstaller 打包后的临时解包目录）。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_HERE = _res_dir()
sys.path.insert(0, _HERE)
# 源码运行时依赖在项目内 lib（qt 的上一级）；打包后依赖已收进 exe，这里会自然跳过
sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

import core

core.enable_dpi_awareness()

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QGridLayout, QMenu

import ui
from tiles import TileButton

# 名称, 模式, 图标, 一句说明
# 注意：这里的顺序就是启动器的排列顺序，ballhost 的托盘菜单也复用这份清单。
FEATURES = [
    ("一键下课", "classover", "classover", "留证 + 拍照 + 录像"),
    ("分贝检测", "decibel", "decibel", "教室音量"),
    ("课堂检测", "monitor", "monitor", "定时巡查课堂纪律"),
    ("倒计时", "countdown", "timer", "课堂计时提醒"),
    ("迟到检测", "late", "late", "上课后谁才坐下"),
    ("AI 助手", "ball", "ball", "键盘 / 语音提问"),
    ("班级记录仪", "recorder", "recorder", "屏幕+摄像头录像"),
    ("上报班主任", "report", "report", "QQ 发送"),
    ("设置中心", "settings", "add", "检测参数设置"),
]


def app_icon():
    for name in ("app.ico", "app.png"):
        p = os.path.join(_HERE, name)
        if os.path.isfile(p):
            return QIcon(p)
    return QIcon()


class Launcher(ui.Win):
    """大屏启动器：功能块按数量自动选择排布，尽量填满矩形、不留空角。

    选列逻辑：从上表里挑第一个能整除的列数。
    - 6 个功能 → 3 列 × 2 行（正好填满）
    - 7 个功能 → 4 列 × 2 行，最后一格跨两列补齐
    - 8 个功能 → 4 列 × 2 行（含「设置中心」，正好填满）
    - 9 个功能 → 3 列 × 3 行（含「课堂检测」与「设置中心」，开源版不隐藏任何入口）
    为什么不用 2 列：2 列会让窗口又高又窄，16:9 屏幕上纵向要伸手够最后一排。
    """

    TILE_BASE_W = 150      # 单块基准宽度（会被缩放并按比例拉伸）
    TILE_BASE_H = 84

    @staticmethod
    def pick_columns(n):
        for cols in (4, 3, 2):
            if n % cols == 0:
                return cols
        return 4

    def __init__(self, spawn):
        cols = self.pick_columns(len(FEATURES))
        rows = (len(FEATURES) + cols - 1) // cols
        base_w = cols * self.TILE_BASE_W + (cols - 1) * ui.GAP + ui.PAD * 2
        base_h = rows * self.TILE_BASE_H + (rows - 1) * ui.GAP + ui.PAD * 2 + 26
        super().__init__(core.APP_NAME, base_w, base_h)
        self.spawn = spawn
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

        grid = QGridLayout()
        grid.setSpacing(ui.GAP)
        n = len(FEATURES)
        for i, (name, mode, icon_name, sub) in enumerate(FEATURES):
            b = TileButton(name, icon_name, h=self.TILE_BASE_H, icon_size=32, font_size=11.5)
            b.setToolTip(sub)
            b.clicked.connect(lambda _=False, m=mode: self.spawn(m))
            row, col = i // cols, i % cols
            # 最后一行只有一格时跨两列，避免右边留一个大洞
            leftover = n % cols
            if i == n - 1 and leftover == 1 and cols >= 2:
                grid.addWidget(b, row, col, 1, 2)
            else:
                grid.addWidget(b, row, col)
        self.body.addLayout(grid, 1)

        self.state = ui.label("就绪", 10, False, ui.FAINT)
        self.state.setFixedHeight(22)
        self.body.addWidget(self.state)
        self._check()
        # 主页面打开时也检查自动下课（托盘没开也能按时触发）
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(20000)
        self._auto_timer.timeout.connect(self._check_auto_classover)
        self._auto_timer.start()

    def _check_auto_classover(self):
        import ballhost
        tag = ballhost.auto_classover_due()
        if not tag:
            return
        core.log("下课", "自动进入下课模式（%s）" % tag)
        try:
            self.spawn("classover")
        except Exception:
            core.log_exception("下课")

    def _menu(self, pos):
        m = QMenu(self)
        m.addAction("打开数据目录", lambda: os.startfile(core.ROOT))
        m.addAction("自检", lambda: self.spawn("selftest"))
        m.addSeparator()
        m.addAction("退出", self.close)
        m.exec(self.mapToGlobal(pos))

    def _check(self):
        import services

        def work():
            return services.aaim_alive()

        def done(ok):
            self.state.setText("Aaim 已连接" if ok else "Aaim 未运行（AI 功能会自动启动它）")
            self.state.setStyleSheet("color: %s;" % (ui.FAINT if ok else ui.WARN))

        self.bg(work, done)


def main():
    mode = sys.argv[1].strip().lower() if len(sys.argv) > 1 else "launcher"
    if len(sys.argv) > 1 and sys.argv[1].startswith("--"):
        mode = "launcher"

    app = QApplication(sys.argv[:1])
    app.setApplicationName(core.APP_NAME)
    app.setQuitOnLastWindowClosed(mode not in ("ball", "classover"))
    ui.apply_style(app)
    app.setWindowIcon(app_icon())

    def spawn(m):
        import ballhost
        subprocess.Popen(ballhost.self_command(m), cwd=_HERE,
                         creationflags=0x00000008, close_fds=True)

    keep = []

    if mode == "classover":
        from classover import ClassOverWindow
        auto = 0
        for a in sys.argv[2:]:
            if a.startswith("--autoclose="):
                try:
                    auto = int(a.split("=", 1)[1])
                except Exception:
                    auto = 0
        w = ClassOverWindow(auto_click_ms=auto)
        w.show()
        w.raise_()
        w.activateWindow()

        # 关掉窗口后进程不能立刻退出：连拍还要在 5 秒、10 秒各拍一张。
        # 用定时器盯着，任务清空就退出。
        state = {"closed": False}

        def on_close():
            state["closed"] = True

        w.closed_without_photo.connect(on_close)
        w.clicked.connect(on_close)

        def watch():
            import classover
            if state["closed"] and not classover.active():
                app.quit()

        timer = QTimer()
        timer.timeout.connect(watch)
        timer.start(300)
        app.exec()
        return

    if mode == "decibel":
        from decibel import DecibelWindow
        keep.append(DecibelWindow())
    elif mode == "monitor":
        from monitor import DetectWindow
        keep.append(DetectWindow())
    elif mode == "countdown":
        from countdown import CountdownWindow
        keep.append(CountdownWindow())
    elif mode == "late":
        from late import LateWindow
        keep.append(LateWindow())
    elif mode == "recorder":
        from recorder import RecorderWindow
        keep.append(RecorderWindow())
    elif mode == "report":
        from report import ReportWindow
        keep.append(ReportWindow())
    elif mode == "settings":
        from settings import SettingsWindow
        keep.append(SettingsWindow())
    elif mode == "ball":
        import ballhost
        host = ballhost.BallHost(app, spawn)
        keep.append(host)
        # 托盘模式没有主窗口，直接在事件循环里常驻
        app.exec()
        return
    elif mode == "selftest":
        import selftest
        keep.append(selftest.SelfTestWindow())
    elif mode == "usb":
        from tray import UsbTray
        tray = UsbTray(app)
        keep.append(tray)
        app.exec()
        return
    else:
        keep.append(Launcher(spawn))

    for w in keep:
        if hasattr(w, "show"):
            w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
