"""班级记录仪：屏幕和摄像头分别存成两个 MP4（不做画中画）。

为什么分开存：
- 屏幕 MP4 用来复盘"谁在上课开了什么窗口/投屏了什么"
- 摄像头 MP4 用来复盘"教室里谁在走动、谁在说话"
画中画会把摄像头缩到 1/4 尺寸，人脸根本看不清，所以分成两个文件各自完整。

为什么是 1 分钟一段（原来是 5 分钟）：
MP4 的索引要等文件关闭才写进去，学生直接拔电源的话，正在写的那个文件整个废掉。
分段越短，最坏情况丢的越少 —— 现在最多丢 1 分钟，而且每 10 秒还落一张 JPG 快照，
就算编码器最后没收尾，也能靠快照把过程对上。
另外课堂检测要拍照时，这里会主动把摄像头让出去（同一台摄像头不能两边同时开），
让出期间只暂停摄像头那一路，屏幕录像不断。
"""
import datetime
import os
import threading
import time

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem

import core
import ui

try:
    import cv2
    import numpy as np
except Exception:
    cv2 = None
    np = None

SEGMENT_SECONDS = 60        # 每段时长（秒）
SNAPSHOT_EVERY_S = 10       # 摄像头快照间隔（秒）


class RecordWorker(threading.Thread):
    def __init__(self, root, minutes, out_width, fps, want_camera, photo_every_s,
                 on_status, on_segment, on_photo, segment_s=SEGMENT_SECONDS,
                 snapshot_every_s=SNAPSHOT_EVERY_S):
        super().__init__(daemon=True)
        self.root = root
        self.minutes = minutes
        self.out_width = out_width
        self.fps = fps
        self.want_camera = want_camera
        self.photo_every_s = photo_every_s
        self.segment_s = max(10, int(segment_s))
        self.snapshot_every_s = max(2, int(snapshot_every_s))
        self.on_status = on_status
        self.on_segment = on_segment
        self.on_photo = on_photo
        self.running = True
        self.session_dir = os.path.join(root, datetime.datetime.now().strftime("%Y%m%d_%H%M"))
        self.photo_dir = os.path.join(self.session_dir, "照片")
        self.snapshot_dir = os.path.join(self.session_dir, "快照")
        self.yield_count = 0

    def stop(self):
        self.running = False

    def run(self):
        if cv2 is None:
            self.on_status("缺少 opencv，无法录像", True)
            return
        import fastgrab

        os.makedirs(self.photo_dir, exist_ok=True)
        os.makedirs(self.snapshot_dir, exist_ok=True)

        feed = None
        cam_on = False
        if self.want_camera:
            feed = core.CameraFeed()
            if feed.start(1280, 720):
                feed = None
            cam_on = feed is not None

        try:
            with open(os.path.join(self.session_dir, "说明.txt"), "w", encoding="utf-8") as f:
                f.write("班级记录仪\n开始：%s\n每段：%d 秒\n屏幕宽度：%d\n帧率：%d\n"
                        "摄像头：%s\n文件：每段两个 MP4（_屏幕 / _摄像头）\n"
                        "实时写盘：每段关闭即落盘，断电最多丢 1 段；快照每 %d 秒一张\n" % (
                            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            self.segment_s, self.out_width, self.fps,
                            "有" if cam_on else "无（本段只录屏幕）",
                            self.snapshot_every_s))
        except Exception:
            pass

        box = core.full_bounds()
        try:
            grabber = fastgrab.Grabber()
        except Exception as e:
            self.on_status("抓屏初始化失败：%s" % e, True)
            return

        seg_index = 0
        last_photo = 0.0
        last_snap = 0.0
        paused = False
        try:
            while self.running:
                # 磁盘保护
                try:
                    import shutil
                    if shutil.disk_usage(self.session_dir).free < 2 * 1024 ** 3:
                        self.on_status("磁盘剩余不足 2GB，已停止", True)
                        break
                except Exception:
                    pass

                seg_index += 1
                seg_start = datetime.datetime.now()
                tag = "第%03d段_%s" % (seg_index, seg_start.strftime("%H%M%S"))
                screen_path = os.path.join(self.session_dir, tag + "_屏幕.mp4")
                cam_path = os.path.join(self.session_dir, tag + "_摄像头.mp4")

                # 先量一帧定屏幕尺寸
                try:
                    first = grabber.grab_bgr(box, self.out_width)
                    h, w = first.shape[:2]
                except Exception as e:
                    self.on_status("抓屏失败：%s" % e, True)
                    break

                screen_writer = cv2.VideoWriter(screen_path, cv2.VideoWriter_fourcc(*"mp4v"),
                                                float(self.fps), (w, h))
                if not screen_writer.isOpened():
                    self.on_status("无法创建屏幕 MP4（编码器不可用）", True)
                    break

                # 摄像头那一路用自己的尺寸，第一帧到齐后再建写入器
                cam_writer = None
                cam_size = None
                if cam_on and feed is not None:
                    for _ in range(40):
                        probe = feed.latest()
                        if probe is not None:
                            cam_size = (probe.shape[1] - probe.shape[1] % 2,
                                        probe.shape[0] - probe.shape[0] % 2)
                            break
                        time.sleep(0.05)
                    if cam_size:
                        cam_writer = cv2.VideoWriter(
                            cam_path, cv2.VideoWriter_fourcc(*"mp4v"),
                            float(self.fps), cam_size)

                interval = max(0.04, 1.0 / self.fps)
                limit = seg_start + datetime.timedelta(seconds=self.segment_s)
                frames = 0
                while self.running and datetime.datetime.now() < limit:
                    t0 = time.time()

                    # 别的东西要用摄像头（课堂检测拍照）→ 先松手，屏幕继续录
                    try:
                        want = core.camera_requested()
                    except Exception:
                        want = False
                    if want and feed is not None:
                        feed.stop()
                        feed = None
                        paused = True
                        self.yield_count += 1
                        core.log("录像", "摄像头让给%s（屏幕继续录）" % "课堂检测")
                        self.on_status("摄像头已让给课堂检测，屏幕继续录像", False)
                    elif not want and paused:
                        paused = False
                        feed = core.CameraFeed()
                        if feed.start(1280, 720):
                            feed = None
                        core.log("录像", "摄像头已收回")

                    try:
                        frame = grabber.grab_bgr(box, self.out_width)
                    except Exception:
                        break
                    try:
                        screen_writer.write(frame)
                        frames += 1
                    except Exception:
                        pass

                    # 摄像头独立写一路（纯摄像头画面，无画中画）
                    if cam_writer is not None and feed is not None:
                        cam = feed.latest()
                        if cam is not None:
                            try:
                                ch, cw = cam.shape[:2]
                                cw2, ch2 = cw - cw % 2, ch - ch % 2
                                if (cw2, ch2) != cam_size:
                                    cam = cv2.resize(cam, cam_size)
                                else:
                                    cam = cam[:ch2, :cw2]
                                cam_writer.write(cam)
                            except Exception:
                                pass

                    # 定时物理拍照（供 AI 识别 / 事后核对）
                    now_t = time.time()
                    if feed is not None and self.photo_every_s > 0 and \
                            now_t - last_photo >= self.photo_every_s:
                        last_photo = now_t
                        cam = feed.latest()
                        if cam is not None:
                            try:
                                p = os.path.join(
                                    self.photo_dir,
                                    datetime.datetime.now().strftime("%H%M%S") + ".png")
                                cv2.imwrite(p, cam)
                                self.on_photo(p)
                            except Exception:
                                pass

                    # 快照：断电保护用（10 秒一张，独立 PNG，永远能打开）
                    if feed is not None and now_t - last_snap >= self.snapshot_every_s:
                        last_snap = now_t
                        cam = feed.latest()
                        if cam is not None:
                            try:
                                cv2.imwrite(os.path.join(
                                    self.snapshot_dir,
                                    datetime.datetime.now().strftime("%H%M%S") + ".png"), cam)
                            except Exception:
                                pass

                    # 状态文字每 2 秒刷一次就够：每帧都发信号会把界面事件队列塞满
                    if now_t - getattr(self, "_last_status_t", 0) >= 2.0:
                        self._last_status_t = now_t
                        self.on_status("录像中：第 %d 段，已录 %d 秒，%s" % (
                            seg_index, frames // max(1, self.fps),
                            "屏幕 + 摄像头" if cam_writer is not None else
                            ("仅屏幕（摄像头暂时让出）" if paused else "仅屏幕")), False)

                    wait = interval - (time.time() - t0)
                    if wait > 0:
                        time.sleep(min(wait, 0.5))

                for w_ in (screen_writer, cam_writer):
                    if w_ is not None:
                        try:
                            w_.release()
                        except Exception:
                            pass

                size = os.path.getsize(screen_path) if os.path.exists(screen_path) else 0
                cam_size_bytes = os.path.getsize(cam_path) if os.path.exists(cam_path) else 0
                self.on_segment(tag, size, screen_path, cam_size_bytes, cam_path)
        except Exception:
            core.log_exception("录像")
            self.on_status("录像异常，已停止", True)
        finally:
            try:
                grabber.close()
            except Exception:
                pass
            if feed is not None:
                feed.stop()
            self.on_status("已停止", False)


class RecorderWindow(ui.Win):
    MAX_WIDTH = 1280
    FPS = 2
    PHOTO_EVERY_S = 60

    # 录像线程不能直接改界面（Qt 只允许主线程碰控件），统一走信号
    _sig_status = Signal(str, bool)
    _sig_segment = Signal(str, int, str, int, str)
    _sig_photo = Signal(str)

    def __init__(self):
        super().__init__("班级记录仪", 560, 428)
        self._worker = None
        self._sig_status.connect(self._on_status)
        self._sig_segment.connect(self._on_segment)
        self._sig_photo.connect(self._on_photo)

        self.path_edit = QLineEdit(os.path.join(core.ROOT, "班级录像"))
        self.path_edit.setMinimumHeight(ui.BTN_H)
        open_btn = ui.button("打开", w=110, h=ui.BTN_H, icon_name="folder", icon_size=22)
        open_btn.clicked.connect(self._open_dir)
        self.body.addWidget(self.row(ui.label("保存到", 11), self.path_edit, open_btn,
                                     h=ui.BTN_H))

        self.start_btn = ui.button("开始录像", primary=True, w=176, h=ui.BTN_H_LARGE,
                                   icon_name="recorder", icon_size=26, size=12)
        self.start_btn.clicked.connect(self._toggle)
        self.state = ui.label("未开始", 11, True, ui.SUB)
        self.body.addWidget(self.row(self.start_btn, self.state, None,
                                     h=ui.BTN_H_LARGE))

        self.list = QListWidget()
        self.body.addWidget(self.list, 1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_hint)
        self._timer.start(2000)

    # ---------- 控制 ----------
    def _open_dir(self):
        p = self.path_edit.text().strip() or os.path.join(core.ROOT, "班级录像")
        try:
            os.makedirs(p, exist_ok=True)
            os.startfile(p)
        except Exception as e:
            self.state.setText("打开目录失败")
            core.log("录像", "打开目录失败：%s" % e)

    def _toggle(self):
        if self._worker is not None:
            self._stop()
        else:
            self._start()

    def _start(self):
        root = self.path_edit.text().strip() or os.path.join(core.ROOT, "班级录像")
        try:
            os.makedirs(root, exist_ok=True)
        except Exception as e:
            self.state.setText("无法创建目录")
            core.log("录像", "创建目录失败：%s" % e)
            return
        self.list.clear()
        cam = core.camera_available()
        self._worker = RecordWorker(
            root, minutes=5, out_width=self.MAX_WIDTH, fps=self.FPS,
            want_camera=cam, photo_every_s=self.PHOTO_EVERY_S,
            on_status=self._sig_status.emit, on_segment=self._sig_segment.emit,
            on_photo=self._sig_photo.emit, segment_s=SEGMENT_SECONDS)
        self._worker.start()
        self.start_btn.setText("停止录像")
        self.start_btn.setIcon(__import__("icons").icon("stop", ui.sp(26), ui.ACCENT))
        core.log("录像", "开始（摄像头=%s）→ %s" % (cam, root))

    def _stop(self):
        w = self._worker
        self._worker = None
        if w is not None:
            w.stop()

    def _on_status(self, text, is_error):
        self.state.setText(text)
        self.state.setStyleSheet("color: %s;" % (ui.DANGER if is_error else ui.OK))
        if text == "已停止" or is_error:
            self.start_btn.setText("开始录像")
            try:
                import icons
                self.start_btn.setIcon(icons.icon("recorder", ui.sp(26), ui.ACCENT))
            except Exception:
                pass
            self._worker = None

    def _on_segment(self, tag, screen_size, screen_path, cam_size, cam_path):
        text = "%s   屏幕 %s" % (tag, core.human(screen_size))
        if cam_size:
            text += "   摄像头 %s" % core.human(cam_size)
        item = QListWidgetItem(text)
        item.setData(0x0100, screen_path)
        self.list.addItem(item)
        self.list.scrollToBottom()

    def _on_photo(self, path):
        core.log("录像", "拍照 " + os.path.basename(path))

    def _refresh_hint(self):
        try:
            import shutil
            d = self.path_edit.text().strip() or core.ROOT
            drive = os.path.splitdrive(os.path.abspath(d))[0] + "\\"
            free = shutil.disk_usage(drive).free
            self.setWindowTitle("班级记录仪 ｜ 磁盘剩余 %s" % core.human(free))
        except Exception:
            pass

    def closeEvent(self, e):
        self._stop()
        super().closeEvent(e)
