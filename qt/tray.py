"""U 盘管理：系统托盘常驻，右键安全弹出；弹出失败才交给 Aaim 弹窗提醒。"""
import threading

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

import core
import services


def _tray_icon():
    """代码画一个「弹出」图标，深底白符号，深浅任务栏都清楚。"""
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    rect = QRectF(3, 3, 58, 58)
    path = QPainterPath()
    path.addRoundedRect(rect, 16, 16)
    grad = QLinearGradient(0, 0, 0, 64)
    grad.setColorAt(0.0, QColor("#4B5563"))
    grad.setColorAt(1.0, QColor("#2C3440"))
    p.fillPath(path, grad)

    p.setPen(Qt.NoPen)
    tri = QPainterPath()
    tri.moveTo(32, 15)
    tri.lineTo(45, 34)
    tri.lineTo(19, 34)
    tri.closeSubpath()
    white = QColor("#F2F5FA")
    p.fillPath(tri, white)
    p.fillRect(QRectF(20, 39, 24, 8), white)
    p.end()
    return QIcon(pm)


def dm_notify(title, text):
    """弹出失败时让 Aaim 在屏幕上提醒。"""
    def work():
        if not services.aaim_alive():
            ok, msg = services.aaim_ensure()
            if not ok:
                core.log("U盘", "Aaim 不可用，无法提醒：%s" % msg)
                return
        prompt = ("U 盘 %s 想弹出，但被占用：%s。"
                  "请在我屏幕上弹一个提醒窗口，说明是哪个程序占用了 U 盘、建议先关闭它再弹出。"
                  "不要操作别的程序。" % (title, text))
        out, err = services.aaim_chat(prompt)
        core.log("U盘", "让 Aaim 提醒：" + ("成功" if out else ("失败 " + (err or ""))))
    threading.Thread(target=work, daemon=True).start()


class UsbTray:
    def __init__(self, app):
        self.app = app
        self.tray = QSystemTrayIcon(_tray_icon(), app)
        self.tray.setToolTip("U 盘管理（安全弹出）")
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._fill)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

        self._known = set()
        self._scan()
        self._timer = QTimer()
        self._timer.timeout.connect(self._scan)
        self._timer.start(3000)
        core.log("U盘", "托盘常驻已启动")

    # ---------- 菜单 ----------
    def _fill(self):
        self.menu.clear()
        head = self.menu.addAction("弹出媒体")
        head.setEnabled(False)
        drives = services.removable_drives()
        if not drives:
            a = self.menu.addAction("未检测到可移动设备")
            a.setEnabled(False)
        else:
            for root, label, total, free in drives:
                text = "%s (%s)   剩余 %s" % (label, root.rstrip("\\"), core.human(free))
                act = self.menu.addAction(text)
                act.triggered.connect(lambda _=False, r=root: self.eject(r))
        self.menu.addSeparator()
        self.menu.addAction("刷新", self._fill)
        self.menu.addAction("测试：让 Aaim 弹一次提醒",
                            lambda: dm_notify("（测试）", "测试程序.exe"))
        self.menu.addSeparator()
        self.menu.addAction("退出", self.quit)

    def _on_activated(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self._fill()
            self.menu.popup(self.tray.geometry().center())

    def _scan(self):
        for root, _, _, _ in services.removable_drives():
            if root not in self._known:
                self._known.add(root)
                core.log("U盘", "检测到插入 %s" % root)

    # ---------- 弹出 ----------
    def eject(self, root):
        self.tray.setToolTip("正在弹出 %s …" % root.rstrip("\\"))

        def work():
            ok, msg = services.eject(root)
            if ok:
                # 静默：不播音、不弹气泡
                core.log("U盘", msg)
            else:
                blockers = services.find_blockers(root)
                who = "、".join(blockers) if blockers else "未知程序"
                core.log("U盘", "弹出失败 %s：%s（占用：%s）" % (root, msg, who))
                dm_notify(root, who)
            self.tray.setToolTip("U 盘管理（安全弹出）")

        threading.Thread(target=work, daemon=True).start()

    def quit(self):
        self._timer.stop()
        self.tray.hide()
        core.log("U盘", "托盘退出")
        self.app.quit()
