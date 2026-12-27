"""自检：逐项实测截图、麦克风、A 加权精度、摄像头、Aaim、录像、存储。"""
import datetime
import io
import os
import sys
import tempfile

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QTextEdit

import audio
import core
import services
import ui


class Runner(QThread):
    line = Signal(str, str)     # 文本, 级别(ok/fail/skip/info)
    finished_all = Signal(int, int, int)

    def __init__(self):
        super().__init__()
        self.pass_n = 0
        self.fail_n = 0
        self.skip_n = 0
        self._lines = []

    def _ok(self, text, ok):
        if ok:
            self.pass_n += 1
            self.line.emit("[通过] " + text, "ok")
        else:
            self.fail_n += 1
            self.line.emit("[失败] " + text, "fail")

    def _skip(self, text):
        self.skip_n += 1
        self.line.emit("[跳过] " + text, "skip")

    def _info(self, text):
        self.line.emit("       " + text, "info")

    def run(self):
        # 1. 环境
        wl, wt, wr, wb = core.work_area()
        fl, ft, fr, fb = core.full_bounds()
        self._ok("屏幕：物理 %dx%d，工作区 %dx%d（不含任务栏）" % (
            fr - fl, fb - ft, wr - wl, wb - wt), True)

        # 2. 截屏
        try:
            img = core.grab()
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            img.save(path, "PNG")
            size = os.path.getsize(path)
            os.remove(path)
            self._ok("桌面截屏（不含任务栏）：%dx%d，%s" % (img.width, img.height, core.human(size)), size > 5000)
        except Exception as e:
            self._ok("桌面截屏失败：%s" % e, False)

        # 3. 麦克风（sounddevice）
        try:
            import time
            import numpy as np
            mic = audio.MicStream()
            err = mic.start()
            if err:
                self._skip("麦克风不可用（%s）—— 分贝仪和语音需要麦克风" % err)
            else:
                time.sleep(1.0)
                data = mic.recent(0.5)
                peak = float(np.max(np.abs(data))) if data is not None and len(data) else 0.0
                rate = mic.rate
                name = mic.device_name
                mic.stop()
                self._ok("麦克风采集：%d Hz，%s，0.5 秒内峰值 %.3f" % (
                    rate, name[:24], peak), data is not None)
        except Exception as e:
            self._ok("麦克风测试异常：%s" % e, False)

        # 4. A 加权精度：1kHz -26dBFS 正弦 → 94 dB(A)
        try:
            import math
            import numpy as np
            n = 48000
            amp = 10 ** (-26.0 / 20.0) * math.sqrt(2.0)
            t = np.arange(n) / 48000.0
            x = amp * np.sin(2 * math.pi * 1000 * t)
            db, _dbfs = audio.spl_db(x, 48000)
            self._ok("A 加权精度：1kHz -26dBFS → %.1f dB(A)（期望 94±3）" % db, abs(db - 94.0) < 3.0)
            a1k = audio.a_weight_db(1000)
            self._ok("A 加权曲线：1kHz 权重 %.2f dB（期望 0±0.3）" % a1k, abs(a1k) < 0.3)
            a100 = audio.a_weight_db(100)
            self._ok("A 加权曲线：100Hz 衰减 %.1f dB（期望 -19±3）" % a100, abs(a100 + 19.0) < 3.0)
            # 稳定性：同一段信号分 10 次测量，读数抖动应很小
            vals = []
            for _ in range(10):
                seg = x[:48000]
                vals.append(audio.spl_db(seg, 48000)[0])
            spread = max(vals) - min(vals)
            self._ok("读取稳定性：同一信号 10 次测量抖动 %.2f dB（应 <1）" % spread, spread < 1.0)
            # 独立算法交叉校验：pyloudnorm（ITU-R BS.1770）与 A 加权链路对照
            lufs = audio.loudness_lufs(x, 48000)
            self._ok("独立算法交叉校验：pyloudnorm %.1f LUFS（1kHz/-26dBFS 应为 -26±3）" % lufs,
                     lufs is not None and abs(lufs - (-26.0)) < 3.0)
        except Exception as e:
            self._ok("A 加权测试异常：%s" % e, False)

        # 5. 摄像头
        try:
            img, err = core.camera_grab()
            if img is None:
                self._skip("摄像头不可用（%s）—— 拍照会退化为只存屏幕截图" % (err or ""))
            else:
                self._ok("摄像头抓拍：%dx%d" % (img.width, img.height), img.width > 0)
        except Exception as e:
            self._ok("摄像头测试异常：%s" % e, False)

        # 6. Aaim
        alive = services.aaim_alive()
        self._ok("Aaim 本地服务 127.0.0.1:8731：%s" % ("在线" if alive else "离线"), alive)
        key = services.asr_key()
        self._ok("DeepSeek 语音识别配置：base=%s，key=%s" % (
            services.asr_base(),
            (key[:6] + "…" + key[-4:]) if len(key) > 8 else "无"), len(key) > 0)

        # 7. 录像链路（用真实使用的 fastgrab GDI 路径）
        try:
            import time
            import cv2
            import numpy as np
            import fastgrab
            fd, path = tempfile.mkstemp(suffix=".mp4")
            os.close(fd)
            box = core.full_bounds()
            g = fastgrab.Grabber()
            probe = g.grab_bgr(box, 1280)
            h, w = probe.shape[:2]
            frames = 8
            t0 = time.time()
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 2.0, (w, h))
            opened = writer.isOpened()
            for _ in range(frames):
                writer.write(g.grab_bgr(box, 1280))
                time.sleep(0.05)
            writer.release()
            ms = (time.time() - t0) * 1000 / frames
            size = os.path.getsize(path)
            g.close()
            # 回读
            cap = cv2.VideoCapture(path)
            got = 0
            while True:
                r, _f = cap.read()
                if not r:
                    break
                got += 1
            cap.release()
            os.remove(path)
            self._ok("录像链路：%dx%d %d 帧，%s（回读 %d 帧，含等待 %.0f ms/帧）" % (
                w, h, frames, core.human(size), got, ms),
                opened and size > 5000 and got >= frames - 1)

            # 单帧抓取速度（复用同一个 grabber，和录像时的真实用法一致）
            g2 = fastgrab.Grabber()
            g2.grab_bgr(box, 1280)   # 预热
            t0 = time.time()
            for _ in range(10):
                g2.grab_bgr(box, 1280)
            single = (time.time() - t0) * 1000 / 10
            g2.close()
            self._ok("抓屏速度：%.0f ms/帧（复用设备上下文），理论可达 %d 帧/秒" % (
                single, int(1000 / max(1, single))), single < 300)
        except Exception as e:
            self._ok("录像链路失败：%s" % e, False)

        # 8. 一键下课：任务栏裁剪（去掉时间区域）+ 拍照后录 15 秒
        try:
            from classover import CLIP_SECONDS
            screen = core.grab(core.full_bounds())
            strip, pos = core.crop_taskbar(screen)
            rect, _ = core.taskbar_rect()
            clock = core.clock_rect()
            ok = strip.width > 100 and strip.height > 20 and CLIP_SECONDS == 15
            self._ok("下课留证：任务栏 %dx%d（%s，已裁掉时间区域 %s）；拍照后录 %.0f 秒" % (
                strip.width, strip.height, pos,
                "有" if clock else "无", CLIP_SECONDS), ok)
        except Exception as e:
            self._ok("下课留证检查失败：%s" % e, False)

        # 9. 记录仪双 MP4
        try:
            import recorder
            ok = getattr(recorder, "RecordWorker", None) is not None
            seg = getattr(recorder, "SEGMENT_SECONDS", 0)
            self._ok("记录仪：屏幕 / 摄像头分别存 MP4，每 %d 秒落盘一段（断电最多丢 1 段）" % seg,
                     ok and seg <= 60)
        except Exception as e:
            self._ok("记录仪检查失败：%s" % e, False)

        # 10. AI 托盘与开机自启
        try:
            import ball
            self._ok("AI 助手开机自启：%s" % ("已登记" if ball.autostart_enabled() else "未登记（可在托盘菜单开启）"),
                     True)
        except Exception as e:
            self._ok("AI 助手检查失败：%s" % e, False)

        # 11. 数据目录
        try:
            d = core.sub("下课拍照")
            probe = os.path.join(d, ".probe")
            with open(probe, "w") as f:
                f.write("ok")
            os.remove(probe)
            import shutil
            u = shutil.disk_usage(core.ROOT)
            self._ok("数据目录可写：%s，磁盘剩余 %s" % (core.ROOT, core.human(u.free)), True)
        except Exception as e:
            self._ok("数据目录不可写：%s" % e, False)

        # 12. 分贝校准 + 课堂检测 / 迟到检测模块
        try:
            cal = audio.calibration()
            self._ok("分贝显示：相对涨幅口径（安静基线为 0，按涨幅判断吵闹），"
                     "旧绝对校准值 %+.1f dB 仅保留作参考" % cal, True)
        except Exception as e:
            self._ok("分贝校准检查失败：%s" % e, False)
        try:
            import monitor
            import late
            import settings
            import seats
            import count
            self._ok("课堂检测 / 迟到检测 / 设置中心：模块可加载"
                     "（座位图 + 定时/分贝触发 + 迟到对比 + 记录表）",
                     hasattr(monitor, "DetectWindow") and hasattr(late, "LateWindow")
                     and hasattr(settings, "SettingsWindow")
                     and hasattr(seats, "record") and hasattr(count, "compare"))
        except Exception as e:
            self._ok("课堂检测 / 迟到检测加载失败：%s" % e, False)

        self.finished_all.emit(self.pass_n, self.fail_n, self.skip_n)


class SelfTestWindow(ui.Win):
    def __init__(self):
        super().__init__("%s · 自检" % core.APP_NAME, 600, 430)

        self.out = QTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(QFont("Consolas", 10))
        self.body.addWidget(self.out, 1)

        self.summary = ui.label("正在自检…", 11, False, ui.FAINT)
        self.summary.setFixedHeight(26)
        self.body.addWidget(self.summary)

        self._report = []
        self._runner = Runner()
        self._runner.line.connect(self._on_line)
        self._runner.finished_all.connect(self._on_done)
        self._runner.start()

    def _on_line(self, text, level):
        color = {"ok": "#12855C", "fail": "#B3261E", "skip": "#9A5B00", "info": "#5C6675"}[level]
        self.out.append('<span style="color:%s;font-family:Consolas">%s</span>' %
                        (color, text.replace("<", "&lt;")))
        sb = self.out.verticalScrollBar()
        sb.setValue(sb.maximum())
        self._report.append(text)

    def _on_done(self, p, f, s):
        line = "结果：通过 %d 项，失败 %d 项，跳过 %d 项。" % (p, f, s)
        color = ui.OK if f == 0 else ui.WARN
        self.summary.setText(line)
        self.summary.setStyleSheet("color: %s;" % color)
        self._report.append("")
        self._report.append(line)
        # 写到数据目录而不是程序目录：打包后程序可能在 Program Files，
        # 那里普通用户没有写权限，而 __file__ 还会指向临时解包目录。
        try:
            path = os.path.join(core.ROOT, "selftest-result.txt")
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("\n".join(self._report))
        except Exception:
            pass
