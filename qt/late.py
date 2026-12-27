"""迟到检测：上课后第 15 秒拍一张，第 60 秒再拍一张，比「人数」。

为什么比人数而不是比「谁新坐下来」：
- 人数是 AI 最容易数准的指标，两张照片各数一遍、相减，误差比逐人比对小；
- 老师站在讲台上不动，两张里都有，会被单列成「老师」而不算进学生人数，
  所以「学生 +1」基本就等于「有一个人晚进来了」。

口径和其它模块一致：位置报座位的阵列坐标 (x, y)（x=列，y=排），人物用穿着描述区分（颜色、款式、图案都可补充），
不写性别、年龄、长相、发型、姓名。
"""
import datetime
import os
import tempfile
import threading
import time

from PySide6.QtCore import QTime, Qt, Signal
from PySide6.QtWidgets import (QHeaderView, QMessageBox, QSpinBox, QTableWidget,
                               QTableWidgetItem, QTimeEdit)

import core
import count
import icons
import ui

DIR_NAME = "迟到检测"


class LateWindow(ui.Win):
    # 时间, 之前人数, 现在人数, 新增人数, 名单, 图片
    _sig_row = Signal(str, int, int, int, str, str)
    _sig_status = Signal(str, str)

    def __init__(self):
        super().__init__("迟到检测", 760, 560)
        self._running = False
        self._busy = False
        self._records = []
        self._images = {}          # 图片只存内存
        self._max_images = 40
        self._dir = core.sub(DIR_NAME)
        self._session_dir = None
        self._t0 = 0.0

        self._sig_row.connect(self._on_row)
        self._sig_status.connect(self._on_status)

        self.start_btn = ui.button("开始检测", primary=True, w=168, h=ui.BTN_H_LARGE,
                                   icon_name="late", icon_size=26, size=12)
        self.start_btn.clicked.connect(self._toggle)
        self.state = ui.label("未开始", 11, True, ui.SUB)
        self.state.setWordWrap(True)
        self.body.addWidget(self.row(self.start_btn, self.state, None,
                                     h=ui.BTN_H_LARGE))

        self.clock_edit = QTimeEdit()
        self.clock_edit.setDisplayFormat("HH:mm")
        self.clock_edit.setTime(QTime.currentTime())
        self.clock_edit.setFixedWidth(ui.sp(110))
        self.clock_edit.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.first_s = QSpinBox()
        self.first_s.setRange(5, 300)
        self.first_s.setSingleStep(5)
        self.first_s.setValue(15)
        self.first_s.setSuffix(" 秒")
        self.first_s.setFixedWidth(ui.sp(96))
        self.first_s.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.second_s = QSpinBox()
        self.second_s.setRange(10, 600)
        self.second_s.setSingleStep(10)
        self.second_s.setValue(60)
        self.second_s.setSuffix(" 秒")
        self.second_s.setFixedWidth(ui.sp(96))
        self.second_s.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.body.addWidget(self.row(
            ui.label("上课", 11, True), self.clock_edit,
            ui.label("第 1 张", 11), self.first_s,
            ui.label("第 2 张", 11), self.second_s, None, h=ui.BTN_H))

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "之前 → 现在", "新增", "新增学生"])
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.itemDoubleClicked.connect(lambda *_: self._open_photo())
        self.body.addWidget(ui.table_frame(self.table), 1)

        self.photo_btn = ui.button("原图", w=84, h=ui.BTN_H - 14, size=10)
        self.photo_btn.setStyleSheet("text-decoration: none;")
        self.photo_btn.clicked.connect(self._open_photo)
        self.open_btn = ui.button("目录", w=84, h=ui.BTN_H - 14, size=10)
        self.open_btn.setStyleSheet("text-decoration: none;")
        self.open_btn.clicked.connect(
            lambda: os.path.exists(self._dir) and os.startfile(self._dir))
        self.count_lbl = ui.label("新增 0 人", 10, False, ui.FAINT)
        self.body.addWidget(self.row(self.photo_btn, self.open_btn,
                                     self.count_lbl, None, h=ui.BTN_H))


        self._load_settings()

    # ---------- 记忆 ----------
    def _load_settings(self):
        st = core.load_state()
        try:
            hh, mm = str(st.get("迟到_上课时间", "08:00")).split(":")
            self.clock_edit.setTime(QTime(int(hh), int(mm)))
        except Exception:
            pass
        try:
            self.first_s.setValue(int(st.get("迟到_第一张秒", 15)))
            self.second_s.setValue(int(st.get("迟到_第二张秒", 60)))
        except Exception:
            pass

    def _save_settings(self):
        st = core.load_state()
        st["迟到_上课时间"] = self.clock_edit.time().toString("HH:mm")
        st["迟到_第一张秒"] = self.first_s.value()
        st["迟到_第二张秒"] = self.second_s.value()
        core.save_state(st)

    # ---------- 控制 ----------
    def _toggle(self):
        if self._running:
            self._stop("已停止")
        else:
            self._start()

    def _start(self):
        self._save_settings()
        if self.second_s.value() <= self.first_s.value():
            QMessageBox.information(self, "迟到检测",
                                    "第 2 张的时间要大于第 1 张，否则比不出人数变化。")
            return
        core.prune_day_dirs(self._dir, keep_days=1)
        now = datetime.datetime.now()
        t = self.clock_edit.time()
        start = now.replace(hour=t.hour(), minute=t.minute(), second=0, microsecond=0)
        if start < now - datetime.timedelta(minutes=1):
            # 已经过了上课时间：从「现在」开始数秒，免得一开就结束
            start = now
        self._t0 = start.timestamp()
        self._session_dir = os.path.join(self._dir, now.date().isoformat())
        os.makedirs(self._session_dir, exist_ok=True)
        self._records = []
        self.table.setRowCount(0)
        self._count_refresh()

        self._running = True
        self.start_btn.setText("停止检测")
        self.start_btn.setIcon(icons.icon("stop", ui.sp(26), ui.ACCENT))
        core.log("迟到", "开始：上课 %s，第 1 张 %d 秒，第 2 张 %d 秒" % (
            t.toString("HH:mm"), self.first_s.value(), self.second_s.value()))
        self._on_status("已开始：第 1 张还有 %d 秒" % self._left(self.first_s.value()), ui.OK)
        self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def _stop(self, msg):
        self._running = False
        self.start_btn.setText("开始检测")
        self.start_btn.setIcon(icons.icon("late", ui.sp(26), ui.ACCENT))
        self._on_status(msg, ui.SUB)
        core.log("迟到", msg)

    def _left(self, at_s):
        return max(0, int(round(self._t0 + at_s - time.time())))

    def _sleep_until(self, at_s, label):
        """等到「上课后第 at_s 秒」。期间每秒报一次倒计时，点停止就返回 False。"""
        while True:
            if not self._running:
                return False
            left = self._t0 + at_s - time.time()
            if left <= 0:
                return True
            self._sig_status.emit("%s：还有 %d 秒" % (label, int(left + 0.5)), ui.ACCENT)
            time.sleep(0.5)

    # ---------- 主流程 ----------
    def _shot(self, tag):
        """拍一张，图片只放内存，返回 (token, 错误)。不落盘。"""
        stamp = datetime.datetime.now()
        try:
            with core.camera_borrow(DIR_NAME):
                img, err = core.camera_grab(warm=3, timeout_s=3.0)
        except Exception as e:
            return None, "拍照异常：%s" % e
        if img is None:
            return None, err or "没有摄像头"
        blank, mean, peak = core.image_blank(img)
        if blank:
            core.log("迟到", "%s 照片全黑（均值 %.1f 峰值 %d）" % (tag, mean, peak))
            return None, "照片是黑的（亮度 %.0f），请检查摄像头/开灯" % mean
        token = stamp.strftime("%H%M%S_%f") + "_" + tag
        self._images[token] = img
        while len(self._images) > self._max_images:
            self._images.pop(next(iter(self._images)), None)
        return token, None

    def _persist_img(self, token):
        """把内存图落盘到「迟到检测/日期」，返回可长期打开的路径。"""
        img = self._images.get(token)
        if img is None:
            return None
        try:
            return core.save_png(img, "迟到检测")
        except Exception:
            return None

    def _temp_jpg(self, token):
        img = self._images.get(token)
        if img is None:
            return None
        path = os.path.join(tempfile.gettempdir(),
                            "seewo_late_%d.png" % int(time.time() * 1000))
        try:
            img.save(path, "PNG")
            return path
        except Exception:
            return None

    def _work(self):
        try:
            if not self._sleep_until(self.first_s.value(), "第 1 张"):
                return
            p1, err = self._shot("迟到1")
            if not p1:
                self._sig_status.emit("第 1 张失败：" + err, ui.DANGER)
                return
            if not self._sleep_until(self.second_s.value(), "第 2 张"):
                return
            p2, err = self._shot("迟到2")
            if not p2:
                self._sig_status.emit("第 2 张失败：" + err, ui.DANGER)
                return
            self._sig_status.emit("AI 正在数两张照片的人数…", ui.ACCENT)
            f1, f2 = self._persist_img(p1), self._persist_img(p2)
            if not f1 or not f2:
                self._sig_status.emit("迟到对比：图片保存失败", ui.DANGER)
                return
            res, err = count.compare(f1, f2, timeout=180)
            t = datetime.datetime.now().strftime("%H:%M:%S")
            if not res:
                self._sig_status.emit("对比失败：" + (err or "")[:40], ui.DANGER)
                return
            before = int(res.get("之前") or 0)
            after = int(res.get("现在") or 0)
            delta = int(res.get("新增") or 0)
            names = count.names_text(res.get("名单") or [])
            self._sig_row.emit(t, before, after, delta, names, p2)
        except Exception as e:
            core.log_exception("迟到")
            self._sig_status.emit("异常：%s" % e, ui.DANGER)
        finally:
            self._busy = False
            if self._running:
                self._finish_after_work()

    def _finish_after_work(self):
        n = sum(1 for r in self._records if int(r["新增"]) > 0)
        self._stop("检测完成：新增 %d 人" % n)

    # ---------- 表格 ----------
    def _on_row(self, t, before, after, delta, names, path):
        self._records.append({"时间": t, "之前": before, "现在": after,
                              "新增": delta, "名单": names, "图片": path})
        r = self.table.rowCount()
        self.table.insertRow(r)
        delta_txt = ("+%d 人" % delta) if delta > 0 else "没有"
        who = names if delta > 0 else "这一分钟内没有新人坐下"
        for c, text in enumerate([t, "%d → %d" % (before, after), delta_txt, who]):
            it = QTableWidgetItem(text)
            it.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            if c == 0:
                it.setData(Qt.UserRole, path)
            if delta > 0 and c >= 2:
                it.setForeground(Qt.red)
            self.table.setItem(r, c, it)
        self.table.resizeRowToContents(r)
        self.table.scrollToBottom()
        self._count_refresh()
        if delta > 0:
            self._on_status("发现迟到：新增 %d 人 %s" % (delta, names), ui.DANGER)
        else:
            self._on_status("没有新增（%d → %d 人）" % (before, after), ui.OK)
        core.log("迟到", "%s 之前 %d 现在 %d 新增 %d %s" % (t, before, after, delta, names[:80]))

    def _count_refresh(self):
        n = sum(1 for r in self._records if int(r["新增"]) > 0)
        self.count_lbl.setText("新增 %d 人" % n)

    def _open_photo(self):
        r = self.table.currentRow()
        if r < 0 and self.table.rowCount():
            r = self.table.rowCount() - 1
        if r < 0:
            self._on_status("还没有记录", ui.WARN)
            return
        it = self.table.item(r, 0)
        token = it.data(Qt.UserRole) if it else None
        img = self._images.get(token) if token else None
        if img is None:
            try:
                os.startfile(core.sub("迟到检测"))
                self._on_status("单图已释放，已打开迟到检测记录文件夹", ui.SUB)
            except Exception:
                self._on_status("未找到单图，已打开记录目录", ui.WARN)
            return
        try:
            tmp = os.path.join(tempfile.gettempdir(),
                               "seewo_late_%d.png" % int(time.time() * 1000))
            img.save(tmp, "PNG")
            os.startfile(tmp)
        except Exception as e:
            self._on_status("打不开图片：%s" % e, ui.DANGER)

    def _on_status(self, text, color):
        self.state.setText(text)
        self.state.setStyleSheet("color: %s;" % color)

    def closeEvent(self, e):
        if self._running:
            self._stop("窗口关闭，已停止")
        super().closeEvent(e)
