"""验证本版改动，结果直接写入 result.txt（避免控制台编码/缓冲问题）。

用法：%PY% qt\verify.py
"""
import io
import os
import sys
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(1, os.path.join(os.path.dirname(_HERE), "lib"))

OUT = os.path.join(_HERE, "result.txt")
_buf = []


def say(msg=""):
    _buf.append(str(msg))
    _flush()


def _flush():
    try:
        with io.open(OUT, "w", encoding="utf-8") as f:
            f.write("\n".join(_buf))
    except Exception:
        pass


def main():
    import core
    core.enable_dpi_awareness()

    # 先把 QApplication 建好：ball.tray_icon() 要画 QPixmap，
    # 没有 QApplication 时 Qt 会直接 abort（不是 Python 异常，抓不住）
    from PySide6.QtWidgets import QApplication
    import ui
    app = QApplication(sys.argv[:1])
    ui.apply_style(app)

    say("=" * 62)
    say("1. 一键下课：任务栏留证（去掉时间区域）→ 拍照 → 录 15 秒")
    say("=" * 62)
    import classover
    say("  录像时长: %.0f 秒 / %d fps" % (classover.CLIP_SECONDS, classover.CLIP_FPS))

    d = os.path.join(core.sub("下课拍照"), "_vtest")
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):
        try:
            os.remove(os.path.join(d, f))
        except Exception:
            pass

    screen_img = None
    try:
        screen_img = core.grab(core.full_bounds())
        say("  定格输入: %dx%d（整屏，含任务栏）" % (screen_img.width, screen_img.height))
    except Exception as e:
        say("  截屏失败: %s" % e)

    got = []
    job = classover.PhotoThenVideo(d, "vtest", screen_img)
    job.taskbar_saved.connect(lambda p: got.append(("任务栏", p)))
    job.photo_saved.connect(lambda p: got.append(("拍照", p)))
    job.run()          # 同步跑完（无摄像头时不会跑满 15 秒）
    for kind, p in got:
        say("  %s: %s %s" % (kind, os.path.basename(p or "（无）"),
                             core.human(os.path.getsize(p)) if p and os.path.exists(p) else ""))

    files = sorted(os.listdir(d))
    png = [f for f in files if f.endswith(".png")]
    mp4 = [f for f in files if f.endswith(".mp4")]
    say("  目录: %s" % "、".join(files))
    say("  只有任务栏 PNG、没有整屏截图: %s" % ("是" if png == ["vtest_任务栏.png"] else "否"))
    say("  视频文件: %s" % ("有" if mp4 else "无（本机无摄像头，属预期）"))

    import shutil
    shutil.rmtree(d, ignore_errors=True)

    say()
    say("=" * 62)
    say("2. 记录仪：屏幕与摄像头分开存，60 秒一段实时落盘")
    say("=" * 62)
    import inspect
    import recorder
    src = inspect.getsource(recorder.RecordWorker.run)
    say("  代码产出 _屏幕.mp4: %s" % ("是" if "_屏幕.mp4" in src else "否"))
    say("  代码产出 _摄像头.mp4: %s" % ("是" if "_摄像头.mp4" in src else "否"))
    say("  分段秒数: %d（≤60 才算实时）" % recorder.SEGMENT_SECONDS)
    say("  快照间隔: %d 秒" % recorder.SNAPSHOT_EVERY_S)
    say("  有让出摄像头逻辑: %s" % ("是" if "camera_requested" in src else "否"))

    root = os.path.join(core.ROOT, "班级录像")
    status, segs = [], []
    w = recorder.RecordWorker(
        root, minutes=1, out_width=960, fps=2, want_camera=False, photo_every_s=2,
        on_status=lambda t, e: status.append(t),
        on_segment=lambda tag, s, sp, cs, cp: segs.append((tag, s, sp, cs, cp)),
        on_photo=lambda p: None, segment_s=5)
    w.start()
    time.sleep(12)
    w.stop()
    w.join(timeout=8)
    say("  最后状态: %s" % (status[-1] if status else "(无)"))
    for tag, s, sp, cs, cp in segs:
        import cv2
        cap = cv2.VideoCapture(sp)
        n = 0
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            n += 1
        cap.release()
        say("  段 %s  屏幕 %s  回读 %d 帧" % (tag, core.human(s), n))

    say()
    say("=" * 62)
    say("3. 分贝：校准 + 预处理")
    say("=" * 62)
    import numpy as np
    import audio
    say("  当前校准: %+.1f dB（安静按 %d dB）" % (audio.calibration(), int(audio.QUIET_TARGET)))
    x = np.zeros(48000 * 6, dtype=np.float32)
    tt = np.arange(x.size) / 48000.0
    x[48000:48000 * 5] = 0.2 * np.sin(2 * np.pi * 440 * tt[:48000 * 4])
    wav, secs = audio.prepare_wav(x, 48000)
    say("  6 秒（首尾静音）→ %.2f 秒 WAV，%d KB" % (secs, len(wav) // 1024))

    say()
    say("=" * 62)
    say("4. 课堂检测 / 迟到检测")
    say("=" * 62)
    import monitor
    import late
    m = monitor.DetectWindow()
    say("  课堂检测窗口 %dx%d，表格列 %d（自动换行=%s）" % (
        m.width(), m.height(), m.table.columnCount(), m.table.wordWrap()))
    say("  计时：固定/随机，分钟 %d~%d，次数 %d~%d（0=只按分贝）" % (
        m.minutes.minimum(), m.minutes.maximum(), m.times.minimum(), m.times.maximum()))
    say("  分贝触发阈值可记忆: %d dB" % m.db_th.value())
    say("  座位图: %s" % m._seat_text())
    rows = monitor._parse_json_array('[{"位置":"(x=5, y=3)","衣服":"红色外套"}]')
    say("  JSON 解析: %d 条 %s" % (len(rows), rows))
    say("  空数组=都在座位: %s / 空话不算: %s" % (
        monitor._explicit_empty("[]"), not monitor._explicit_empty("图太黑看不清")))
    l = late.LateWindow()
    say("  迟到检测窗口 %dx%d，上课 %s，盯 %d 分钟，每 %d 秒" % (
        l.width(), l.height(), l.clock_edit.time().toString("HH:mm"),
        l.window_min.value(), l.every_s.value()))

    say()
    say("=" * 62)
    say("5. 功能清单")
    say("=" * 62)
    import app as app_mod
    for name, mode, icon, sub in app_mod.FEATURES:
        say("  %-10s  %-10s  %s" % (name, mode, sub))
    say("  功能数: %d" % len(app_mod.FEATURES))

    say()
    say("完成")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        say()
        say("异常:")
        say(traceback.format_exc())
