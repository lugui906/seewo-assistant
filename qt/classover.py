"""一键下课：静默覆盖层 + 任务栏留证 + 拍照后录 15 秒视频。

为什么这样做（按老师提的要求改过）：
1. 屏幕上不出现任何"点击任意位置：拍照并留存"之类的文字 ——
   覆盖层只把当前桌面定格住，再把任务栏的时钟改成实时走动的，
   学生看不出画面被冻住了，也就不会躲镜头。
2. 不再保存整个桌面截图（涉及别的窗口里的内容），只截任务栏，
   并且裁掉时间区域。
3. 触发后先物理拍照（要拿到学生还在座位上那一刻），
   随后再录 15 秒摄像头视频，把起身离开的过程记录下来。
"""
import datetime
import os
import time

from PySide6.QtCore import QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

import core
import ui

CLIP_SECONDS = 15.0     # 拍照后录制多长的视频
CLIP_FPS = 15


def _pil_to_pixmap(img):
    img = img.convert("RGB")
    data = img.tobytes("raw", "RGB")
    qimg = QImage(data, img.width, img.height, img.width * 3, QImage.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


class PhotoThenVideo(QThread):
    """触发后：先拍一张照片，再录 CLIP_SECONDS 秒视频。

    只碰 PIL/OpenCV/文件 IO，不碰 Qt 控件 ——
    覆盖层关闭后任务还要能继续跑完（这是原来连拍留下的结论）。
    """

    photo_saved = Signal(str)      # 第一张（照片）落盘
    taskbar_saved = Signal(str)    # 任务栏截图落盘
    all_done = Signal(int, str)    # 录像帧数, 备注

    def __init__(self, day_dir, stamp, screen_img):
        super().__init__()
        self.day_dir = day_dir
        self.stamp = stamp
        self.screen_img = screen_img
        self.notes = []

    # ---------- 任务栏 ----------
    def _save_taskbar(self):
        if self.screen_img is None:
            return None
        try:
            strip, pos = core.crop_taskbar(self.screen_img)
            path = os.path.join(self.day_dir, self.stamp + "_任务栏.png")
            strip.save(path, "PNG")
            core.protect_file(path)
            core.log("下课", "任务栏留证 %dx%d（%s，已去掉时间区域）" % (
                strip.width, strip.height, pos))
            self.taskbar_saved.emit(path)
            return path
        except Exception as e:
            self.notes.append("任务栏截图失败：%s" % e)
            core.log_exception("下课")
            return None

    # ---------- 主流程 ----------
    def run(self):
        try:
            self._save_taskbar()

            photo = None
            try:
                img, err = core.camera_grab(warm=3, timeout_s=3.0)
            except Exception as e:
                img, err = None, "摄像头异常：%s" % e
            if img is None:
                self.notes.append(err or "没有摄像头")
            else:
                try:
                    photo = os.path.join(self.day_dir, self.stamp + "_拍照.png")
                    img.save(photo, "PNG")
                    core.protect_file(photo)
                    core.log("下课", "拍照 %s" % photo)
                    blank, mean, peak = core.image_blank(img)
                    if blank:
                        self.notes.append("照片偏黑（亮度 %d），可能没开灯或镜头被挡" % peak)
                        core.log("下课", "照片偏黑：均值 %.1f 峰值 %d" % (mean, peak))
                except Exception as e:
                    photo = None
                    self.notes.append("保存照片失败：%s" % e)
            # 不论照片成败都要通知界面关闭覆盖层：老师点完就不该再被挡住
            self.photo_saved.emit(photo or "")

            try:
                clip = os.path.join(self.day_dir, self.stamp + "_录像.mp4")
                frames, err = core.record_clip(clip, seconds=CLIP_SECONDS,
                                               fps=CLIP_FPS)
                if frames:
                    core.protect_file(clip)
                    core.log("下课", "录像 %d 帧（%.0f 秒）%s" % (frames, CLIP_SECONDS, clip))
                else:
                    self.notes.append("录像失败：" + (err or "没有画面"))
            except Exception as e:
                self.notes.append("录像异常：%s" % e)
                core.log_exception("下课")
        except Exception:
            core.log_exception("下课")
        finally:
            self.all_done.emit(1, "；".join(n for n in self.notes if n))


# 正在跑的任务。必须在这里留引用：覆盖层窗口关闭后会被销毁，
# 任务只挂在窗口上就会跟着被回收，后面的录像就没了。
_ACTIVE = []


def start_series(day_dir, stamp, screen_img, on_photo, marks=None):
    """启动「拍任务栏 → 拍照 → 录 15 秒视频」。marks 参数保留兼容旧调用。"""
    job = PhotoThenVideo(day_dir, stamp, screen_img)
    _ACTIVE.append(job)
    job.photo_saved.connect(on_photo)

    def _finished(_n, notes):
        core.log("下课", "收尾完成%s" % (("：" + notes) if notes else ""))
        try:
            _ACTIVE.remove(job)
        except Exception:
            pass

    job.all_done.connect(_finished)
    job.start()
    return job


def active():
    """还有任务在跑吗（main 用它决定什么时候退出进程）。"""
    return len(_ACTIVE) > 0


class ClassOverWindow(QWidget):
    """全屏覆盖层：定格桌面 + 实时时钟，不显示任何提示文字。"""

    clicked = Signal()          # 用户点了（已经开始拍照）
    closed_without_photo = Signal()
    all_done = Signal(int, str)

    def __init__(self, auto_click_ms=0):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setCursor(Qt.ArrowCursor)
        self._busy = False
        self._fired = False
        self.job = None

        self._dpr = self.devicePixelRatioF() or 1.0
        # 整个物理屏幕都定格（含任务栏），这样任务栏时钟也能画成实时的
        self._bounds = core.full_bounds()
        fl, ft, fr, fb = self._bounds
        self.setGeometry(int(fl / self._dpr), int(ft / self._dpr),
                         int((fr - fl) / self._dpr), int((fb - ft) / self._dpr))

        self._pixmap = None
        self._screen_img = None
        self._clock_patch = None
        self._clock_box = None
        self._clock_bg = QColor("#202020")
        self._clock_fg = QColor("#FFFFFF")
        try:
            self._screen_img = core.grab(self._bounds)
            self._pixmap = _pil_to_pixmap(self._screen_img)
            self._pixmap.setDevicePixelRatio(self._dpr)
            core.log("下课", "定格画面 %dx%d（物理）" % (
                self._screen_img.width, self._screen_img.height))
            self._prepare_clock()
        except Exception as e:
            core.log("下课", "截屏失败，直接退出：%s" % e)
            QTimer.singleShot(0, self.close)
            return

        self._clock = QTimer(self)
        self._clock.timeout.connect(self.update)
        self._clock.start(200)

        if auto_click_ms > 0:
            QTimer.singleShot(auto_click_ms, self.take_photo)

    # ---------- 任务栏时钟（让定格画面看起来是活的） ----------
    def _prepare_clock(self):
        """算出时钟区域、底色、文字颜色，后面每 200ms 重画一次时间。"""
        try:
            box = core.clock_rect()
            if box is None:
                return
            l, t, r, b = box
            img = self._screen_img.crop(box)
            # 取四条边缘的中位色当底色：那里肯定是任务栏背景，不是字
            px = []
            for x in range(0, img.width, max(1, img.width // 40)):
                px.append(img.getpixel((x, 1)))
                px.append(img.getpixel((x, img.height - 2)))
            if not px:
                return
            bg = tuple(sorted(c[i] for c in px)[len(px) // 2] for i in range(3))
            lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
            self._clock_bg = QColor(*bg)
            self._clock_fg = QColor("#0B0F14") if lum > 130 else QColor("#FFFFFF")
            self._clock_patch = _pil_to_pixmap(img)
            self._clock_box = QRectF(l / self._dpr, t / self._dpr,
                                     img.width / self._dpr, img.height / self._dpr)
        except Exception:
            core.log_exception("下课")

    def _paint_clock(self, p):
        if self._clock_box is None:
            return
        box = self._clock_box
        # 先用纯底色盖住原来定格的时间，再写新时间
        p.fillRect(box, self._clock_bg)
        now = datetime.datetime.now()
        f = QFont(ui.FONT_FAMILY)
        f.setPixelSize(max(9, int(box.height() * 0.30)))
        p.setFont(f)
        p.setPen(self._clock_fg)
        fm = QFontMetrics(f)
        line_h = fm.height()
        t1 = now.strftime("%H:%M:%S")   # 任务栏时间精确到秒
        t2 = now.strftime("%Y/%m/%d")
        f2 = QFont(ui.FONT_FAMILY)
        f2.setPixelSize(max(8, int(box.height() * 0.30)))
        p.setFont(f2)
        fm2 = QFontMetrics(f2)
        total = line_h + fm2.height() + 2
        y0 = box.y() + (box.height() - total) / 2
        p.setFont(f)
        p.drawText(QRectF(box.x(), y0, box.width(), line_h + 2),
                   Qt.AlignCenter, t1)
        p.setFont(f2)
        p.drawText(QRectF(box.x(), y0 + line_h, box.width(), fm2.height() + 2),
                   Qt.AlignCenter, t2)

    # ---------- 绘制 ----------
    def paintEvent(self, e):
        p = QPainter(self)
        if self._pixmap is not None:
            p.drawPixmap(0, 0, self._pixmap)
        else:
            p.fillRect(self.rect(), QColor("#000000"))
        self._paint_clock(p)

    # ---------- 交互 ----------
    def mousePressEvent(self, e):
        self.take_photo()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            core.log("下课", "Esc 退出，未拍照")
            self.close()

    def take_photo(self):
        if self._fired:
            return
        self._fired = True
        self._busy = True

        day_dir = os.path.join(core.sub("下课拍照"), datetime.date.today().isoformat())
        os.makedirs(day_dir, exist_ok=True)
        core.protect_dir(day_dir)
        stamp = datetime.datetime.now().strftime("%H%M%S")

        self.job = start_series(day_dir, stamp, self._screen_img,
                                on_photo=self._on_photo)

    def _on_photo(self, photo):
        self.clicked.emit()
        self._flash_and_close()

    def _flash_and_close(self):
        self._clock.stop()
        ov = QWidget(self)
        ov.setGeometry(self.rect())
        ov.setStyleSheet("background: white;")
        ov.show()
        ov.raise_()
        QTimer.singleShot(130, self.close)

    def closeEvent(self, e):
        if not self._fired:
            self.closed_without_photo.emit()
        super().closeEvent(e)
