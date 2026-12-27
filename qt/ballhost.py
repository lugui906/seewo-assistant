"""AI 小助手的托盘宿主：托盘图标 + 小面板 + 回答全文窗口。

单独一个文件是因为 ball.py 已经比较长，而托盘这块逻辑（升级图标、
开机自启、菜单、多窗口协同）和面板本体可以分开看。
"""
import datetime
import os
import re
import sys

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

import ball
import core
import icons
import ui


def self_command(mode):
    """生成"启动自己某个模式"的命令行（兼容源码运行和 PyInstaller 打包）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, mode]
    return [sys.executable, os.path.abspath(sys.argv[0]), mode]


AUTO_FIRED_KEY = "下课_自动已触发"
AUTO_GRACE_SEC = 300   # 错过目标分钟后 5 分钟内仍补触发


def auto_classover_due(now=None):
    """返回今天应触发的 "日期 时间" 标记；不需要触发返回 None。"""
    if not bool(core.state_get("下课_自动开启", True)):
        return None
    now = now or datetime.datetime.now()
    for key, default in (("下课_自动时间1", "12:13"),
                         ("下课_自动时间2", "17:43")):
        val = str(core.state_get(key, default) or default)
        if not re.match(r"^\d{1,2}:\d{2}$", val):
            continue
        try:
            hh, mm = [int(x) for x in val.split(":")]
        except Exception:
            continue
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        delta = (now - target).total_seconds()
        if delta < 0 or delta > AUTO_GRACE_SEC:
            continue
        tag = "%s %s" % (now.date().isoformat(), val)
        if str(core.state_get(AUTO_FIRED_KEY, "") or "") == tag:
            continue
        core.state_set(AUTO_FIRED_KEY, tag)
        return tag
    return None


class BallHost(QObject):
    """托盘常驻宿主。"""

    def __init__(self, app, spawn):
        super().__init__()
        self.app = app
        self.spawn = spawn
        self.panel = ball.Panel(self)
        self._answer_win = None
        self._busy = False
        self._auto_fired = set()
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(20000)
        self._auto_timer.timeout.connect(self._check_auto_classover)
        self._auto_timer.start()

        self.tray = QSystemTrayIcon(ball.tray_icon(), app)
        self.tray.setToolTip(ball.TRAY_TIP)
        self._menu = QMenu()
        self._menu.aboutToShow.connect(self._fill_menu)
        self.tray.setContextMenu(self._menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

        app.setQuitOnLastWindowClosed(False)
        core.log("助手", "托盘已启动")

        # 自启项自愈：值缺失/为空/指向旧路径都纠正回来
        try:
            import sys as _sys
            exe = _sys.executable
            ok, val = ball.ensure_autostart(exe, "ball")
            core.log("助手", "自启项%s" % ("正常" if ok else "已修复"))
        except Exception as e:
            core.log("助手", "自启项校验失败：%s" % e)

        # 图标刚加到托盘时系统才写设置项，所以要稍等一下再提升
        QTimer.singleShot(1200, self._promote)

    # ---------- 自动下课 ----------
    def _check_auto_classover(self):
        tag = auto_classover_due()
        if not tag:
            return
        core.log("下课", "自动进入下课模式（%s）" % tag)
        try:
            self.spawn("classover")
        except Exception:
            core.log_exception("下课")

    # ---------- 托盘图标 ----------
    def _promote(self):
        exe = sys.executable
        ball.promote_tray_icon(exe, ball.TRAY_TIP)

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle()

    def _fill_menu(self):
        self._menu.clear()
        self._menu.addAction("打开面板", self.toggle)
        act = self._menu.addAction("查看完整回答", self.show_last_answer)
        act.setEnabled(bool(self.panel._answer))
        self._menu.addSeparator()

        tools = self._menu.addMenu("打开工具")
        for name, mode, icon_name, sub in _features():
            a = tools.addAction(icons.icon(icon_name, 20), name)
            a.triggered.connect(lambda _=False, m=mode: self.spawn(m))

        self._menu.addSeparator()
        auto = self._menu.addAction("开机启动")
        auto.setCheckable(True)
        auto.setChecked(ball.autostart_enabled())
        auto.toggled.connect(self._set_autostart)
        self._menu.addAction("退出", self.quit)

    # ---------- 动作 ----------
    def toggle(self):
        if self.panel.isVisible():
            self.panel.hide()
            return
        self.panel.show()
        self.panel.place_near_tray()
        self.panel.raise_()
        self.panel.activateWindow()

    def set_busy(self, on):
        self._busy = on
        self.tray.setToolTip(ball.TRAY_TIP + ("（正在处理…）" if on else ""))

    def show_answer(self, question, answer):
        if self._answer_win is not None:
            try:
                self._answer_win.close()
            except Exception:
                pass
        self._answer_win = ball.AnswerWindow(question, answer)
        self._answer_win.show()
        self._answer_win.raise_()
        self._answer_win.activateWindow()

    def show_last_answer(self):
        if self.panel._answer:
            self.show_answer(self.panel._question, self.panel._answer)

    def _set_autostart(self, on):
        if getattr(sys, "frozen", False):
            ball.set_autostart(sys.executable, "ball", on)
        else:
            ball.set_autostart(sys.executable, '"%s" ball' % os.path.abspath(sys.argv[0]), on)

    def quit(self):
        try:
            self.tray.hide()
        except Exception:
            pass
        core.log("助手", "退出")
        self.app.quit()


def _features():
    """和启动器保持同一份功能清单（避免两处不同步）。"""
    try:
        import app as app_mod
        return app_mod.FEATURES
    except Exception:
        return []
