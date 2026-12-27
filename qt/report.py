"""一键上报班主任：班长写内容，交给 Aaim 在后台用 QQ 发出去。

提示词里明确告诉 AI：如果只是打开程序就用命令行启动，别用图形自动化。
"""
import datetime
import os

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QHBoxLayout, QTextEdit

import core
import services
import ui

PROMPT = (
    "用 QQ 给班主任发一条消息。请在你自己的后台/虚拟桌面里操作，"
    "不要抢占我当前的鼠标键盘和前台窗口。消息内容原样如下：\r\n<<<\r\n{body}\r\n>>>\r\n"
    "发送完成后用一句话告诉我结果。\r\n"
    "补充说明：如果我的要求只是打开某个程序或APP，请直接用命令行方式启动"
    "（例如 start、explorer、cmd /c start），不要用图形界面自动化去点按钮。"
)


class _SendThread(QThread):
    delta = Signal(str)
    done = Signal(bool, str)

    def __init__(self, body):
        super().__init__()
        self.body = body

    def run(self):
        # 这里不能让 AI 自动重试：重试可能导致同一条消息发两遍
        out, err = services.aaim_chat(PROMPT.format(body=self.body),
                                      on_delta=lambda s: self.delta.emit(s),
                                      retry_on_empty=False)
        if out is None:
            self.done.emit(False, err or "发送失败")
        else:
            self.done.emit(True, out)


class ReportWindow(ui.Win):
    def __init__(self):
        super().__init__("上报班主任", 560, 420)
        self._thread = None

        self.text = QTextEdit()
        self.text.setPlainText("班级状况不佳")
        self.text.setFont(ui.font(12))
        self.body.addWidget(self.text, 1)

        self.send_btn = ui.button("发给班主任", primary=True, w=200, h=ui.BTN_H_LARGE,
                                  icon_name="report", icon_size=26, size=12)
        self.send_btn.clicked.connect(self._send)
        tpl = ui.button("用模板", w=110, h=ui.BTN_H_LARGE)
        tpl.clicked.connect(self._template)
        self.state = ui.label("QQ 已登录即可", 10.5, False, ui.FAINT)
        self.state.setFixedHeight(ui.BTN_H_LARGE)
        self.body.addWidget(self.row(self.send_btn, tpl, self.state, None,
                                     h=ui.BTN_H_LARGE))

    def _template(self):
        self.text.setPlainText("老师您好，今天班级状况不佳：\n"
                               "1. 课堂纪律：\n2. 作业情况：\n3. 需要您处理的事：")

    def _send(self):
        if self._thread is not None:
            return
        body = self.text.toPlainText().strip()
        if not body:
            self.state.setText("内容不能为空")
            self.state.setStyleSheet("color: %s;" % ui.DANGER)
            return
        self._thread = _SendThread(body)
        self._thread.done.connect(lambda ok, msg: self._done(ok, msg, body))
        self._thread.start()
        self.send_btn.setEnabled(False)
        self.state.setText("已交给 Aaim，正在发送…（不要关窗口）")
        self.state.setStyleSheet("color: %s;" % ui.ACCENT)
        core.log("上报", "开始发送")

    def _done(self, ok, msg, body):
        self._thread = None
        self.send_btn.setEnabled(True)
        if ok:
            self.state.setText("已发送")
            self.state.setStyleSheet("color: %s;" % ui.OK)
            self._save(body, msg)
            core.log("上报", "完成")
        else:
            self.state.setText("发送失败：" + msg[:40])
            self.state.setStyleSheet("color: %s;" % ui.DANGER)
            core.log("上报", "失败：" + msg)

    def _save(self, body, answer):
        try:
            p = os.path.join(core.sub("上报记录"),
                             datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + ".txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("时间：%s\n内容：\n%s\n\nAaim 回复：\n%s\n" % (
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), body, answer))
        except Exception:
            pass
