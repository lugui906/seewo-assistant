"""界面预览（开发验收用）：把每个窗口截图存到 ui-preview/。"""
import os
import sys
import time


def _res_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_HERE = _res_dir()
sys.path.insert(0, _HERE)
sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

import core
core.enable_dpi_awareness()

from PySide6.QtWidgets import QApplication
import ui


class _StubHost:
    """面板需要宿主提供两个方法；预览时用这个假的。"""

    def set_busy(self, on):
        pass

    def show_answer(self, q, a):
        pass

    def screen(self):
        return QApplication.primaryScreen()


def main():
    app = QApplication(sys.argv[:1])
    ui.apply_style(app)

    out = os.path.join(_HERE, "ui-preview")
    os.makedirs(out, exist_ok=True)
    wins = []

    def shot(name, factory):
        try:
            w = factory()
            w.show()
            app.processEvents()
            time.sleep(0.35)
            app.processEvents()
            pm = w.grab()
            pm.save(os.path.join(out, name + ".png"), "PNG")
            print("shot", name, pm.width(), "x", pm.height())
            wins.append(w)
        except Exception as e:
            import traceback
            with open(os.path.join(out, name + "-error.txt"), "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
            print("FAIL", name, e)

    from app import Launcher
    shot("01-launcher", lambda: Launcher(lambda m: None))
    from decibel import DecibelWindow
    shot("02-decibel", lambda: DecibelWindow())
    from monitor import DetectWindow
    shot("03-monitor", lambda: DetectWindow())
    from late import LateWindow
    shot("03b-late", lambda: LateWindow())
    from recorder import RecorderWindow
    shot("04-recorder", lambda: RecorderWindow())
    from report import ReportWindow
    shot("05-report", lambda: ReportWindow())
    from settings import SettingsWindow
    shot("05b-settings", lambda: SettingsWindow())
    from selftest import SelfTestWindow
    shot("06-selftest", lambda: SelfTestWindow())

    from ball import Panel, AnswerWindow
    shot("07-panel", lambda: Panel(_StubHost()))
    shot("08-answer", lambda: AnswerWindow(
        "今天班级状况怎么样？",
        "今天课堂纪律整体比上周好。第三节有两位同学交头接耳，已提醒；"
        "作业交齐率 96%，缺交的是李明和王芳。建议明天早读单独找这两位同学确认原因。"
        "\n\n另外：教室后门附近有两名同学在传纸条，内容需要您课后处理。"))

    for w in wins:
        try:
            w.close()
        except Exception:
            pass
    print("done")


if __name__ == "__main__":
    main()
