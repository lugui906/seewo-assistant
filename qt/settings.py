"""设置中心：课堂检测那些「调一次就不动」的选项集中放这里。

为什么单独开一个窗口：课堂检测的主界面要留给「开始 / 停止 + 记录表」，
计时、分贝阈值、座位图、导出这些平时不碰的选项一挤上去，按钮就够不着了。

约定：
- 改完立刻存盘，不用点「保存」；
- 课堂检测主界面只留「开始/停止 + 迟到对比」，其余（节奏、分贝、座位图、
  迟到秒数、导出、桌面快捷方式、文件夹）都在这里；
- 保存后通知课堂检测（on_saved），它下次开始检测就用新参数。
"""
import os
import threading

from PySide6.QtCore import QTime, QTimer, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QLineEdit, QSpinBox, QTimeEdit)

import core
import seats
import ui
from app_version import APP_NAME, VERSION, COPYRIGHT


class SettingsWindow(ui.Win):
    _sig_status = Signal(str, str)
    _sig_seat = Signal(object, str)     # data, err

    def __init__(self, on_saved=None):
        super().__init__("设置中心", 640, 700, scroll=True)
        self._on_saved = on_saved
        self._busy = False
        self._loading = True
        self.body.setSpacing(ui.sp(6))

        self._sig_status.connect(self._on_status)
        self._sig_seat.connect(self._on_seat)

        self.body.addWidget(ui.section("检测节奏"))

        self.mode = QComboBox()
        self.mode.addItems(["固定间隔", "随机间隔"])
        self.mode.setFixedWidth(ui.sp(110))
        self.mode.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.minutes = QSpinBox()
        self.minutes.setRange(5, 50)
        self.minutes.setSuffix(" 分钟")
        self.minutes.setFixedWidth(ui.sp(110))
        self.minutes.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.times = QSpinBox()
        self.times.setRange(0, 30)
        self.times.setSpecialValueText("只按分贝")
        self.times.setSuffix(" 次")
        self.times.setFixedWidth(ui.sp(96))
        self.times.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.body.addWidget(self.row(self.mode, self.minutes,
                                     ui.label("共", 11), self.times, None, h=ui.BTN_H))

        self.total_min = QSpinBox()
        self.total_min.setRange(10, 120)
        self.total_min.setSingleStep(5)
        self.total_min.setSuffix(" 分钟")
        self.total_min.setFixedWidth(ui.sp(110))
        self.total_min.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.rand_times = QSpinBox()
        self.rand_times.setRange(0, 20)
        self.rand_times.setSpecialValueText("自动")
        self.rand_times.setSuffix(" 次")
        self.rand_times.setFixedWidth(ui.sp(96))
        self.rand_times.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(ui.label("随机抽查", 11), self.total_min,
                                     ui.label("内", 11), self.rand_times,
                                     ui.label("次", 10), None,
                                     h=ui.BTN_H))

        self.db_on = QCheckBox("分贝触发")
        self.db_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.db_th = QSpinBox()
        self.db_th.setRange(5, 100)
        self.db_th.setSuffix(" dB")
        self.db_th.setFixedWidth(ui.sp(96))
        self.db_th.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.db_on, ui.label("涨幅超过", 11), self.db_th,
                                     ui.label("dB 补拍一张", 11), None, h=ui.BTN_H))

        self.db_cool = QSpinBox()
        self.db_cool.setRange(30, 900)
        self.db_cool.setSingleStep(30)
        self.db_cool.setSuffix(" 秒")
        self.db_cool.setFixedWidth(ui.sp(110))
        self.db_cool.setMinimumHeight(ui.sp(ui.BTN_H - 12))

        self.db_sens = QDoubleSpinBox()
        self.db_sens.setRange(0.05, 1.00)
        self.db_sens.setSingleStep(0.05)
        self.db_sens.setDecimals(2)
        self.db_sens.setSuffix(" ×")
        self.db_sens.setFixedWidth(ui.sp(96))
        self.db_sens.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(ui.label("触发冷却", 11), self.db_cool,
                                     ui.label("涨幅敏感度", 11), self.db_sens, None,
                                     h=ui.BTN_H))

        self.dual_on = QCheckBox("双模式巡查")
        self.dual_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.face_mesh_on = QCheckBox("FaceMesh 头姿")
        self.face_mesh_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.nano_on = QCheckBox("NanoDet 人体检测")
        self.nano_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.dual_on, self.face_mesh_on,
                                     self.nano_on, None, h=ui.BTN_H))

        self.voice_on = QCheckBox("语音触发")
        self.voice_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.voice_chars = QSpinBox()
        self.voice_chars.setRange(5, 200)
        self.voice_chars.setSuffix(" 字")
        self.voice_chars.setFixedWidth(ui.sp(96))
        self.voice_chars.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.voice_cool = QSpinBox()
        self.voice_cool.setRange(30, 600)
        self.voice_cool.setSingleStep(30)
        self.voice_cool.setSuffix(" 秒")
        self.voice_cool.setFixedWidth(ui.sp(96))
        self.voice_cool.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.voice_on, ui.label("每多出", 11),
                                     self.voice_chars, ui.label("触发，冷却", 11),
                                     self.voice_cool, None, h=ui.BTN_H))

        self.alert_on = QCheckBox("行为警告弹窗")
        self.alert_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.disk_on = QCheckBox("图片写入磁盘")
        self.disk_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.alert_on, self.disk_on, None, h=ui.BTN_H))

        self.body.addWidget(ui.section("迟到对比"))
        self.late1 = QSpinBox()
        self.late1.setRange(5, 300)
        self.late1.setSingleStep(5)
        self.late1.setSuffix(" 秒")
        self.late1.setFixedWidth(ui.sp(96))
        self.late1.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.late2 = QSpinBox()
        self.late2.setRange(10, 600)
        self.late2.setSingleStep(10)
        self.late2.setSuffix(" 秒")
        self.late2.setFixedWidth(ui.sp(96))
        self.late2.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(ui.label("第 1 张", 11), self.late1,
                                     ui.label("第 2 张", 11), self.late2, None,
                                     h=ui.BTN_H))
        self.body.addWidget(ui.section("座位图"))
        self.seat_lbl = ui.label("", 11, False, ui.SUB)
        self.seat_lbl.setWordWrap(True)
        self.seat_btn = ui.button("录入座位图", w=112, h=ui.BTN_H - 16,
                                  size=10, icon_name="monitor", icon_size=18)
        self.seat_btn.clicked.connect(self._record_seat)
        self.seat_up_btn = ui.button("上传座位图", w=112, h=ui.BTN_H - 16,
                                     size=10, icon_name="folder", icon_size=18)
        self.seat_up_btn.clicked.connect(self._upload_seat)
        self.body.addWidget(self.row(self.seat_btn, self.seat_up_btn,
                                     self.seat_lbl, None, h=ui.BTN_H))
        self.body.addWidget(ui.section("导出"))
        self.auto_export = QCheckBox("自动导出 MD / Excel")
        self.auto_export.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.auto_export, None, h=ui.BTN_H))

        self.body.addWidget(ui.section("自动下课"))
        self.auto_class = QCheckBox("定时下课")
        self.auto_class.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.auto_t1 = QTimeEdit()
        self.auto_t1.setDisplayFormat("HH:mm")
        self.auto_t1.setTime(QTime(12, 13))
        self.auto_t1.setFixedWidth(ui.sp(96))
        self.auto_t1.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.auto_t2 = QTimeEdit()
        self.auto_t2.setDisplayFormat("HH:mm")
        self.auto_t2.setTime(QTime(17, 43))
        self.auto_t2.setFixedWidth(ui.sp(96))
        self.auto_t2.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.auto_class, self.auto_t1,
                                     self.auto_t2, None, h=ui.BTN_H))

        self.body.addWidget(ui.section("检测行为"))
        import monitor as _mon
        self.behavior_boxes = {}
        labels = _mon.BEHAVIOR_ALL
        for i in range(0, len(labels), 4):
            row_boxes = []
            for lb in labels[i:i + 4]:
                cb = QCheckBox(lb)
                cb.setMinimumHeight(ui.sp(ui.BTN_H - 22))
                cb.setChecked(lb in _mon.BEHAVIOR_DEFAULT)
                self.behavior_boxes[lb] = cb
                row_boxes.append(cb)
            while len(row_boxes) < 4:
                row_boxes.append(None)
            row_boxes.append(None)
            self.body.addWidget(self.row(*row_boxes, h=ui.BTN_H - 12))

        self.recheck_on = QCheckBox("行为复核（二次确认，默认关）")
        self.recheck_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.recheck_on, None, h=ui.BTN_H - 6))

        self.body.addWidget(ui.section("AI 接口"))
        import llm as _llm
        _cfg = _llm.config()
        self.llm_base = QLineEdit()
        self.llm_base.setText(_cfg["base_url"])
        self.llm_base.setPlaceholderText("https://api.deepseek.com")
        self.llm_key = QLineEdit()
        self.llm_key.setText(_cfg["api_key"])
        self.llm_key.setEchoMode(QLineEdit.Password)
        self.llm_key.setPlaceholderText("API Key")
        self.llm_model = QLineEdit()
        self.llm_model.setText(_cfg["model"])
        self.llm_model.setPlaceholderText("deepseek-flash")
        self.body.addWidget(self.row(ui.label("地址", 11), self.llm_base, None, h=ui.BTN_H))
        self.body.addWidget(self.row(ui.label("密钥", 11), self.llm_key, None, h=ui.BTN_H))
        self.body.addWidget(self.row(ui.label("模型", 11), self.llm_model, None, h=ui.BTN_H))
        self.think_on = QCheckBox("深度思考")
        self.think_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.budget = QDoubleSpinBox()
        self.budget.setRange(0.1, 100.0)
        self.budget.setDecimals(2)
        self.budget.setSingleStep(0.5)
        self.budget.setSuffix(" 元/周")
        self.budget.setFixedWidth(ui.sp(120))
        self.budget.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.body.addWidget(self.row(self.think_on, ui.label("预算", 11),
                                     self.budget, None, h=ui.BTN_H))
        self.spend_lbl = ui.label("", 10, False, ui.FAINT)
        self.body.addWidget(self.spend_lbl)

        self.body.addWidget(ui.section("入口"))
        self.sc_btn = ui.button("桌面快捷方式", w=132, h=ui.BTN_H - 16,
                                size=10, icon_name="add", icon_size=18)
        self.sc_btn.clicked.connect(self._make_shortcut)
        self.mdir_btn = ui.button("目录", w=76, h=ui.BTN_H - 18, size=9,
                                  icon_name="folder", icon_size=18)
        self.mdir_btn.clicked.connect(self._open_monitor_dir)
        self.open_btn = ui.button("数据", w=76, h=ui.BTN_H - 18, size=9,
                                  icon_name="folder", icon_size=18)
        self.open_btn.clicked.connect(self._open_dir)
        self.body.addWidget(self.row(self.sc_btn, self.mdir_btn, self.open_btn, None,
                                     h=ui.BTN_H))

        self.body.addWidget(ui.section("测试入口"))
        self.test_src_lbl = ui.label("", 9, False, ui.FAINT)
        self.test_src_lbl.setWordWrap(True)
        self.test_pick_btn = ui.button("选择测试视频", w=132, h=ui.BTN_H - 18, size=9,
                                       icon_name="folder", icon_size=18)
        self.test_pick_btn.clicked.connect(self._pick_test_video)
        self.test_clear_btn = ui.button("恢复摄像头", w=112, h=ui.BTN_H - 18, size=9)
        self.test_clear_btn.clicked.connect(self._clear_test_video)
        self.body.addWidget(self.row(self.test_pick_btn, self.test_clear_btn,
                                     self.test_src_lbl, None, h=ui.BTN_H - 10))

        self.clear_btn = ui.button("一键清空", w=112, h=ui.BTN_H - 18, size=9)
        self.clear_btn.setToolTip("删除课堂检测 / 迟到检测 / 下课拍照 / 班级录像里的图片和视频")
        self.clear_btn.clicked.connect(self._clear_media)
        self.body.addWidget(self.row(self.clear_btn, None, h=ui.BTN_H))
        self._clear_confirm = False

        self.close_btn = ui.button("关闭", w=100, h=ui.BTN_H - 16, size=10)
        self.close_btn.clicked.connect(self.close)
        self.state = ui.label("", 10, False, ui.FAINT)
        self.state.setWordWrap(True)
        self.body.addWidget(ui.hline())
        self.body.addWidget(self.row(self.close_btn, self.state, None, h=ui.BTN_H))
        self._footer()

        self._load()
        self._loading = False
        self._refresh_seat()
        self._refresh_test_source()

    # ---------------- 读 / 存 ----------------
    def _clear_media(self):
        """两段式确认：第一次点变成「再点确认」，4 秒内再点才真删。"""
        if not self._clear_confirm:
            self._clear_confirm = True
            self.clear_btn.setText("再点确认")
            QTimer.singleShot(4000, self._clear_reset)
            return
        self._clear_reset()
        try:
            n = core.clear_media()
            self._on_status("已清空 %d 项图片 / 视频" % n, ui.OK)
        except Exception as e:
            self._on_status("清空失败：%s" % e, ui.DANGER)

    def _clear_reset(self):
        self._clear_confirm = False
        try:
            self.clear_btn.setText("一键清空")
        except Exception:
            pass

    def _upload_seat(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择座位图", "", "图片 (*.jpg *.jpeg *.png *.webp)")
        if not path:
            return
        self._on_status("正在分析座位图…", ui.ACCENT)

        def done(r):
            data, err = r if isinstance(r, tuple) else (None, "分析失败")
            if data:
                self._refresh_seat()
                self._on_status("座位图已更新：%s 排 × %s 列" % (
                    data.get("rows"), data.get("cols")), ui.OK)
            else:
                self._on_status(err or "分析失败", ui.DANGER)

        self.bg(lambda: seats.record_from_file(path), done)

    def _load(self):
        st = core.load_state()
        self.mode.setCurrentIndex(1 if st.get("检测_随机") else 0)
        try:
            self.minutes.setValue(int(st.get("检测_间隔分钟", 10)))
        except Exception:
            self.minutes.setValue(10)
        try:
            self.times.setValue(int(st.get("检测_次数", 3)))
        except Exception:
            self.times.setValue(3)
        try:
            self.total_min.setValue(int(st.get("检测_抽查总时长", 40)))
        except Exception:
            self.total_min.setValue(40)
        try:
            self.rand_times.setValue(int(st.get("检测_抽查次数", 0)))
        except Exception:
            self.rand_times.setValue(0)
        self.db_on.setChecked(bool(st.get("检测_分贝触发", False)))
        try:
            self.db_th.setValue((lambda v: v if 5 <= v <= 100 else 45)(
                int(st.get("检测_分贝阈值", 45))))
        except Exception:
            self.db_th.setValue(45)
        try:
            self.db_cool.setValue((lambda v: v if 30 <= v <= 900 else 180)(
                int(st.get("检测_分贝冷却秒", 180))))
        except Exception:
            self.db_cool.setValue(300)
        try:
            self.db_sens.setValue((lambda v: v if 0.05 <= v <= 1.0 else 0.25)(
                float(st.get("检测_分贝敏感度", 0.25))))
        except Exception:
            self.db_sens.setValue(0.25)
        import monitor as _mon
        raw = str(st.get("检测_行为清单", "") or "")
        selected = [x for x in raw.split(",") if x] if raw else _mon.BEHAVIOR_DEFAULT
        for k, cb in self.behavior_boxes.items():
            cb.setChecked(k in selected)
        self.recheck_on.setChecked(bool(st.get("检测_复核", False)))
        self.dual_on.setChecked(bool(st.get("检测_双模式", False)))
        self.face_mesh_on.setChecked(bool(st.get("检测_FaceMesh", False)))
        self.nano_on.setChecked(bool(st.get("检测_NanoDet", False)))
        self.voice_on.setChecked(bool(st.get("检测_语音触发", False)))
        self.voice_chars.setValue(int(st.get("检测_语音字数", 20) or 20))
        self.voice_cool.setValue(int(st.get("检测_语音冷却秒", 180) or 180))
        self.alert_on.setChecked(bool(st.get("检测_弹窗提醒", False)))
        self.disk_on.setChecked(bool(st.get("检测_图片落盘", False)))
        try:
            self.late1.setValue(int(st.get("迟到_第一张秒", 15)))
        except Exception:
            self.late1.setValue(15)
        try:
            self.late2.setValue(int(st.get("迟到_第二张秒", 60)))
        except Exception:
            self.late2.setValue(60)
        import llm as _llm
        _cfg = _llm.config()
        self.llm_base.setText(str(st.get("LLM_API_BASE") or _cfg["base_url"]))
        self.llm_key.setText(str(st.get("LLM_API_KEY") or _cfg["api_key"]).strip().strip('"'))
        self.llm_model.setText(str(st.get("LLM_MODEL") or _cfg["model"]))
        self.think_on.setChecked(bool(st.get("LLM_允许思考", False)))
        self.budget.setValue(float(st.get("LLM_周预算", 2.0) or 2.0))
        import llm as _llm2
        used, bud, half = _llm2.spend_info()
        self.spend_lbl.setText("本周已花 %.3f / %.2f 元%s" % (
            used, bud, "（已过半，思考已停）" if half else ""))
        self.auto_class.setChecked(bool(st.get("下课_自动开启", True)))
        for edit, key, dflt in ((self.auto_t1, "下课_自动时间1", QTime(12, 13)),
                                (self.auto_t2, "下课_自动时间2", QTime(17, 43))):
            try:
                hh, mm = str(st.get(key, dflt.toString("HH:mm"))).split(":")
                edit.setTime(QTime(int(hh), int(mm)))
            except Exception:
                edit.setTime(dflt)
        if "检测_自动导出" in st:
            auto = bool(st.get("检测_自动导出"))
        else:
            auto = st.get("检测_导出选择") != "never"
        self.auto_export.setChecked(auto)

        # 改一个控件存一次盘，不需要「保存」按钮
        self.mode.currentIndexChanged.connect(self._store)
        self.minutes.valueChanged.connect(self._store)
        self.total_min.valueChanged.connect(self._store)
        self.rand_times.valueChanged.connect(self._store)
        self.times.valueChanged.connect(self._store)
        self.db_on.stateChanged.connect(self._store)
        self.db_th.valueChanged.connect(self._store)
        self.dual_on.stateChanged.connect(self._store)
        self.face_mesh_on.stateChanged.connect(self._store)
        self.nano_on.stateChanged.connect(self._store)
        self.voice_on.stateChanged.connect(self._store)
        self.voice_chars.valueChanged.connect(self._store)
        self.voice_cool.valueChanged.connect(self._store)
        self.alert_on.stateChanged.connect(self._store)
        self.disk_on.stateChanged.connect(self._store)
        self.db_cool.valueChanged.connect(self._store)
        self.db_sens.valueChanged.connect(self._store)
        self.auto_export.stateChanged.connect(self._store)
        self.late1.valueChanged.connect(self._store)
        self.late2.valueChanged.connect(self._store)
        self.llm_base.editingFinished.connect(self._store)
        self.llm_key.editingFinished.connect(self._store)
        self.llm_model.editingFinished.connect(self._store)
        self.think_on.stateChanged.connect(self._store)
        self.budget.valueChanged.connect(self._store)
        self.auto_class.stateChanged.connect(self._store)
        self.auto_t1.timeChanged.connect(self._store)
        self.auto_t2.timeChanged.connect(self._store)
        for cb in self.behavior_boxes.values():
            cb.stateChanged.connect(self._store)
        self.recheck_on.stateChanged.connect(self._store)

    def _store(self, *_a):
        if self._loading:
            return
        st = core.load_state()
        st["检测_随机"] = self.mode.currentIndex() == 1
        st["检测_间隔分钟"] = self.minutes.value()
        st["检测_抽查总时长"] = self.total_min.value()
        st["检测_抽查次数"] = self.rand_times.value()
        st["检测_次数"] = self.times.value()
        st["检测_分贝触发"] = self.db_on.isChecked()
        st["检测_分贝阈值"] = self.db_th.value()
        st["检测_分贝冷却秒"] = self.db_cool.value()
        st["检测_分贝敏感度"] = self.db_sens.value()
        st["检测_行为清单"] = ",".join(
            k for k, cb in self.behavior_boxes.items() if cb.isChecked())
        st["检测_复核"] = self.recheck_on.isChecked()
        st["检测_双模式"] = self.dual_on.isChecked()
        st["检测_FaceMesh"] = self.face_mesh_on.isChecked()
        st["检测_NanoDet"] = self.nano_on.isChecked()
        st["检测_语音触发"] = self.voice_on.isChecked()
        st["检测_语音字数"] = self.voice_chars.value()
        st["检测_语音冷却秒"] = self.voice_cool.value()
        st["检测_弹窗提醒"] = self.alert_on.isChecked()
        st["检测_图片落盘"] = self.disk_on.isChecked()
        st["检测_自动导出"] = self.auto_export.isChecked()
        st["迟到_第一张秒"] = self.late1.value()
        st["迟到_第二张秒"] = self.late2.value()
        st["LLM_API_BASE"] = self.llm_base.text().strip()
        st["LLM_API_KEY"] = self.llm_key.text().strip().strip('"').strip("'")
        st["LLM_MODEL"] = self.llm_model.text().strip()
        st["LLM_允许思考"] = self.think_on.isChecked()
        st["LLM_周预算"] = self.budget.value()
        st["下课_自动开启"] = self.auto_class.isChecked()
        st["下课_自动时间1"] = self.auto_t1.time().toString("HH:mm")
        st["下课_自动时间2"] = self.auto_t2.time().toString("HH:mm")
        st["检测_导出选择"] = "always" if self.auto_export.isChecked() else "never"
        core.save_state(st)
        if self._on_saved:
            try:
                self._on_saved()
            except Exception:
                pass

    # ---------------- 入口 ----------------
    def _make_shortcut(self):
        try:
            import ballhost
            cmd = ballhost.self_command("monitor")
            exe = cmd[0]
            args = " ".join('"%s"' % c for c in cmd[1:])
            ok, msg = core.create_shortcut("课堂检测", exe, args)
            if ok:
                self._on_status("已在桌面创建「课堂检测」快捷方式", ui.OK)
            else:
                self._on_status("创建快捷方式失败：%s" % msg, ui.DANGER)
        except Exception as e:
            self._on_status("创建快捷方式失败：%s" % e, ui.DANGER)

    def _open_monitor_dir(self):
        p = core.sub("课堂检测")
        try:
            os.makedirs(p, exist_ok=True)
            os.startfile(p)
        except Exception as e:
            self._on_status("打不开文件夹：%s" % e, ui.DANGER)

    # ---------------- 测试入口 ----------------
    def _refresh_test_source(self):
        src = core.video_source()
        self.test_src_lbl.setText(
            ("测试源：视频 " + os.path.basename(src)) if src else "测试源：摄像头")
        self.test_clear_btn.setEnabled(bool(src))

    def _pick_test_video(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择测试视频", "", "视频 (*.mp4 *.avi *.mkv *.mov *.webm)")
        if not path:
            return
        core.state_set(core.VIDEO_SOURCE_KEY, path)
        self._refresh_test_source()
        self._on_status("测试源已切换为视频：%s" % os.path.basename(path), ui.OK)

    def _clear_test_video(self):
        core.state_set(core.VIDEO_SOURCE_KEY, "")
        self._refresh_test_source()
        self._on_status("已恢复摄像头", ui.OK)

    # ---------------- 座位图 ----------------
    def _refresh_seat(self):
        seat = seats.load()
        self.seat_lbl.setText(seats.summary(seat) +
                              (("：" + str(seat.get("note"))) if (seat or {}).get("note") else ""))
        self.seat_btn.setText("重新录入" if (seat or {}).get("rows") else "录入座位图")

    def _record_seat(self):
        if self._busy:
            return
        self._busy = True
        self.seat_btn.setEnabled(False)
        self._on_status("正在拍座位图…", ui.ACCENT)
        threading.Thread(target=self._seat_work, daemon=True).start()

    def _seat_work(self):
        try:
            data, err = seats.record(progress=lambda t: self._sig_status.emit(t, ui.ACCENT))
            self._sig_seat.emit(data, err or "")
        except Exception as e:
            core.log_exception("设置中心")
            self._sig_seat.emit(None, "座位图异常：%s" % e)
        finally:
            self._busy = False

    def _on_seat(self, data, err):
        self.seat_btn.setEnabled(True)
        self._refresh_seat()
        if data:
            self._on_status("座位图已保存：%s 排 × %s 座" % (data["rows"], data["cols"]), ui.OK)
        else:
            self._on_status(err or "座位图录入失败", ui.DANGER)

    # ---------------- 杂项 ----------------
    def _open_dir(self):
        try:
            os.startfile(core.ROOT)
        except Exception as e:
            self._on_status("打不开目录：%s" % e, ui.DANGER)

    def _footer(self):
        ver = ui.label("%s  v%s" % (APP_NAME, VERSION), 10, True, ui.SUB)
        copy = ui.label(COPYRIGHT, 9, False, ui.FAINT)
        ver.setAlignment(Qt.AlignCenter)
        copy.setAlignment(Qt.AlignCenter)
        self.body.addWidget(ui.hline())
        self.body.addWidget(ver)
        self.body.addWidget(copy)

    def _on_status(self, text, color):
        self.state.setText(text)
        self.state.setStyleSheet("color: %s;" % color)
