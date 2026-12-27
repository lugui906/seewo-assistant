"""基础设施：路径、日志、DPI、截屏、摄像头、界面状态持久化。"""
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import os
import threading
import time
import traceback


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _docs_dir():
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
        return buf.value
    return os.path.expanduser("~")


APP_NAME = "TS SPARK"
OLD_APP_NAME = "希沃助手"


def _migrate_root(path):
    """产品改名后不丢老数据：老目录在、新目录还没有，就整体搬过来。"""
    import shutil
    old = os.path.join(os.path.dirname(path), OLD_APP_NAME)
    try:
        if os.path.isdir(old) and not os.path.exists(path):
            shutil.move(old, path)
    except Exception:
        pass


ROOT = os.path.join(_docs_dir(), APP_NAME)
_migrate_root(ROOT)
STATE_PATH = os.path.join(ROOT, "界面状态.json")


def sub(name):
    p = os.path.join(ROOT, name)
    try:
        os.makedirs(p, exist_ok=True)
    except Exception:
        pass
    return p


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def log(module, text):
    try:
        os.makedirs(ROOT, exist_ok=True)
        path = os.path.join(sub("日志"), datetime.date.today().isoformat() + ".log")
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s [%s] %s\n" % (datetime.datetime.now().strftime("%H:%M:%S"), module, text))
    except Exception:
        pass


def log_exception(module):
    try:
        log(module, "异常：\n" + traceback.format_exc())
    except Exception:
        pass


# ---------- 界面状态（悬浮球位置等） ----------

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(data):
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        if os.path.exists(STATE_PATH):
            os.remove(STATE_PATH)
        os.rename(tmp, STATE_PATH)
    except Exception:
        pass


def state_get(key, default=None):
    return load_state().get(key, default)


def state_set(key, value):
    d = load_state()
    d[key] = value
    save_state(d)


# ---------- 屏幕 ----------

class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


SPI_GETWORKAREA = 0x0030


def work_area():
    r = RECT()
    if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
        return (r.left, r.top, r.right, r.bottom)
    w = ctypes.windll.user32.GetSystemMetrics(0)
    h = ctypes.windll.user32.GetSystemMetrics(1)
    return (0, 0, w, h)


def full_bounds():
    return (0, 0, ctypes.windll.user32.GetSystemMetrics(0),
            ctypes.windll.user32.GetSystemMetrics(1))


def grab(box=None):
    """截屏（PIL Image）。默认整个工作区 = 不含任务栏。"""
    from PIL import ImageGrab
    if box is None:
        box = work_area()
    return ImageGrab.grab(bbox=box, all_screens=False)


def save_png(img, sub_dir):
    d = os.path.join(sub(sub_dir), datetime.date.today().isoformat())
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, datetime.datetime.now().strftime("%H%M%S_%f")[:10] + ".png")
    img.save(path, "PNG")
    return path


# ---------- 图片坐标网格 ----------

GRID_COLS = 8
GRID_ROWS = 8


def grid_overlay(img, cols=GRID_COLS, rows=GRID_ROWS):
    """在图片上叠加 A-H / 1-8 坐标网格，返回新的 PIL 图片。

    只给云端看的副本加网格；本地留存图保持干净，查看器里再按同一套坐标显示。
    """
    from PIL import Image, ImageDraw, ImageFont
    im = img.convert("RGB").copy()
    w, h = im.size
    d = ImageDraw.Draw(im, "RGBA")
    line = (0, 255, 200, 120)
    lw = max(1, w // 900)
    for i in range(1, cols):
        x = int(w * i / cols)
        d.line([(x, 0), (x, h)], fill=line, width=lw)
    for j in range(1, rows):
        y = int(h * j / rows)
        d.line([(0, y), (w, y)], fill=line, width=lw)
    try:
        font = ImageFont.truetype("arialbd.ttf", max(16, h // 34))
    except Exception:
        try:
            font = ImageFont.truetype("arial.ttf", max(16, h // 34))
        except Exception:
            font = ImageFont.load_default()
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    fill = (255, 235, 0, 255)
    stroke = (0, 0, 0, 220)
    for i in range(min(cols, len(letters))):
        x = int((i + 0.5) * w / cols)
        d.text((x, max(2, h // 90)), letters[i] + "列", font=font, fill=fill,
               anchor="mt", stroke_width=2, stroke_fill=stroke)
    for j in range(rows):
        y = int((j + 0.5) * h / rows)
        d.text((max(2, w // 120), y), str(j + 1) + "行", font=font, fill=fill,
               anchor="lm", stroke_width=2, stroke_fill=stroke)
    # 每个格子内直接印坐标，AI 不用自己数行列
    try:
        cell_font = ImageFont.truetype("arialbd.ttf", max(12, h // 42))
    except Exception:
        try:
            cell_font = ImageFont.truetype("arial.ttf", max(12, h // 42))
        except Exception:
            cell_font = font
    cw, ch = w / float(cols), h / float(rows)
    for j in range(rows):
        for i in range(min(cols, len(letters))):
            label = letters[i] + str(j + 1)
            d.text((int(i * cw) + 4, int(j * ch) + 2), label,
                   font=cell_font, fill=fill, stroke_width=2,
                   stroke_fill=stroke)
    return im


def save_grid(src_path, dst_path, cols=GRID_COLS, rows=GRID_ROWS, quality=92):
    """把 src_path 加网格后另存到 dst_path，返回 dst_path。"""
    from PIL import Image
    im = Image.open(src_path)
    grid_overlay(im, cols, rows).save(dst_path, "PNG")
    return dst_path


def annotate_grid_boxes(src_path, boxes, dst_path, cols=GRID_COLS,
                        rows=GRID_ROWS, with_grid=True, quality=90):
    """按网格坐标画疑似范围（不画红框），保存标注图并返回路径。

    boxes: [(网格, 行为), ...]，网格形如 C3（C 列第 3 行）。
    """
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(src_path)
    if with_grid:
        im = grid_overlay(im, cols, rows)
    else:
        im = im.convert("RGB").copy()
    iw, ih = im.size
    d = ImageDraw.Draw(im)
    try:
        tiny = ImageFont.truetype("msyh.ttc", max(8, ih // 80))
    except Exception:
        try:
            tiny = ImageFont.truetype("arial.ttf", max(8, ih // 80))
        except Exception:
            tiny = ImageFont.load_default()
    letters = "ABCDEFGHIJKLMNOP"
    lw = max(3, iw // 320)
    for grid, label in boxes:
        s = str(grid or "").strip().upper()
        if len(s) < 2 or s[0] not in letters:
            continue
        try:
            row = int(s[1:]) - 1
        except Exception:
            continue
        if row < 0 or row >= rows:
            continue
        col = letters.index(s[0])
        if col >= cols:
            continue
        x1, x2 = int(iw * col / cols), int(iw * (col + 1) / cols)
        y1, y2 = int(ih * row / rows), int(ih * (row + 1) / rows)
        # AI 偶尔会偏一格：外圈画 ±1 格的疑似区域，里圈才是 AI 报的中心格
        c0, c1 = max(0, col - 1), min(cols - 1, col + 1)
        r0, r1 = max(0, row - 1), min(rows - 1, row + 1)
        ox1, ox2 = int(iw * c0 / cols), int(iw * (c1 + 1) / cols)
        oy1, oy2 = int(ih * r0 / rows), int(ih * (r1 + 1) / rows)
        d.rectangle([ox1, oy1, ox2, oy2], outline=(255, 200, 0),
                    width=max(2, lw - 1))
        reason = str(label or "").strip()[:28]
        if reason:
            d.text((ox1 + 2, oy1 + 1), reason, font=tiny, fill=(255, 255, 0),
                   stroke_width=1, stroke_fill=(0, 0, 0))
    # 极小字写原因，不改变分辨率
    im.save(dst_path, "PNG")
    return dst_path


def minimize_all_windows():
    """最小化所有 TS SPARK 相关窗口（按进程名或窗口标题识别）。"""
    import ctypes
    from ctypes import wintypes
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        SW_MINIMIZE = 6
        QUERY_INFO = 0x1000
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                      wintypes.LPARAM)
        user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowTextW.argtypes = [wintypes.HWND,
                                          wintypes.LPWSTR, ctypes.c_int]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        titles = ("TS SPARK", "课堂检测", "迟到检测", "一键下课",
                  "倒计时", "设置中心", "分贝检测", "班级记录仪",
                  "上报班主任", "AI 助手", "希沃助手")

        def cb(hwnd, _l):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            base = ""
            h = kernel32.OpenProcess(QUERY_INFO, False, pid.value)
            if h:
                buf = ctypes.create_unicode_buffer(260)
                size = wintypes.DWORD(260)
                if kernel32.QueryFullProcessImageNameW(
                        h, 0, buf, ctypes.byref(size)):
                    base = os.path.basename(buf.value).lower()
                kernel32.CloseHandle(h)
            tbuf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, tbuf, 512)
            title = tbuf.value
            if (base in ("ts spark.exe", "希沃助手.exe") or
                    any(t in title for t in titles)):
                user32.ShowWindow(hwnd, SW_MINIMIZE)
            return True

        user32.EnumWindows(EnumProc(cb), 0)
    except Exception:
        pass


# ---------- 摄像头 ----------

VIDEO_SOURCE_KEY = "检测_摄像头视频"


def video_source():
    """测试用视频源。环境变量 TS_SPARK_CAMERA_VIDEO 优先，其次读状态文件。"""
    path = os.environ.get("TS_SPARK_CAMERA_VIDEO", "").strip().strip('"')
    if not path:
        try:
            path = str(load_state().get(VIDEO_SOURCE_KEY) or "").strip()
        except Exception:
            path = ""
    return path if path and os.path.isfile(path) else ""


def camera_source_desc():
    p = video_source()
    return ("视频：" + os.path.basename(p)) if p else "摄像头"


def _open_camera(width=1920, height=1080):
    """打开摄像头；配置了测试视频时改为打开视频文件。"""
    import cv2
    src = video_source()
    if src:
        try:
            cap = cv2.VideoCapture(src)
            if cap is not None and cap.isOpened():
                # 每次抓帧从不同时间点开始，避免所有检测都看到同一画面
                try:
                    import time as _t
                    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
                    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
                    if total > 1 and fps > 1:
                        dur = total / fps
                        cap.set(cv2.CAP_PROP_POS_MSEC,
                                (time.time() * 0.37 % dur) * 1000.0)
                except Exception:
                    pass
                return cap
        except Exception:
            pass
        # 测试视频打不开就退回真实摄像头，避免功能整体不可用
    for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
        try:
            cap = cv2.VideoCapture(0, backend)
        except Exception:
            continue
        if cap is not None and cap.isOpened():
            try:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            return cap
        try:
            cap.release()
        except Exception:
            pass
    return None


def camera_grab(warm=4, timeout_s=4.0):
    """抓一帧物理摄像头画面，返回 (PIL Image 或 None, 错误说明)。"""
    import time
    try:
        import cv2
        from PIL import Image
    except Exception as e:
        return None, "缺少 cv2/PIL：%s" % e
    cap = _open_camera()
    if cap is None:
        return None, "没有检测到摄像头（或被其它程序占用）"
    try:
        frame = None
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
                if warm <= 1:
                    break
                warm -= 1
            else:
                time.sleep(0.08)
        if frame is None:
            return None, "摄像头没有输出画面"
        return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), None
    except Exception as e:
        return None, "摄像头抓拍失败：%s" % e
    finally:
        try:
            cap.release()
        except Exception:
            pass


def camera_available():
    img, err = camera_grab(warm=2, timeout_s=2.5)
    return img is not None


class CameraFeed:
    """常开的摄像头流：后台线程持续读帧，取最新一帧几乎不耗时。

    录像做画中画、课堂监测定时抓拍都用它，避免反复开关设备。
    """

    def __init__(self):
        self.error = None
        self._cap = None
        self._thread = None
        self._running = False
        self._latest = None
        self._lock = threading.Lock()
        self.size = (0, 0)
        self._is_video = False
        self._fps = 0.0

    def start(self, width=960, height=540):
        self._is_video = bool(video_source())
        cap = _open_camera(width, height)
        if cap is None:
            self.error = "没有检测到摄像头（或被其它程序占用）"
            return self.error
        self._cap = cap
        if self._is_video:
            try:
                import cv2
                self._fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
            except Exception:
                self._fps = 15.0
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return None

    def _loop(self):
        import time
        fail = 0
        while self._running and self._cap is not None:
            try:
                ok, frame = self._cap.read()
            except Exception:
                ok, frame = False, None
            if ok and frame is not None:
                fail = 0
                with self._lock:
                    self._latest = frame
                    if self.size == (0, 0):
                        self.size = (frame.shape[1], frame.shape[0])
            else:
                if self._is_video and self._cap is not None:
                    try:
                        self._cap.set(1, 0)  # CAP_PROP_POS_FRAMES
                    except Exception:
                        pass
                    time.sleep(0.03)
                    continue
                fail += 1
                if fail > 60:
                    self.error = "摄像头读取失败"
                    break
                time.sleep(0.05)
            if self._is_video and self._fps > 1:
                time.sleep(1.0 / min(30.0, self._fps))
            else:
                time.sleep(0.01)

    def latest(self):
        with self._lock:
            return None if self._latest is None else self._latest.copy()

    @property
    def running(self):
        return self._running

    def stop(self):
        self._running = False
        if self._thread is not None:
            try:
                self._thread.join(timeout=1.5)
            except Exception:
                pass
            self._thread = None
        cap, self._cap = self._cap, None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


# ---------------- 任务栏（下课留证：只留任务栏，不留整个桌面） ----------------

def taskbar_rect():
    """返回 (rect, 位置) —— 任务栏的物理像素矩形，位置是 bottom/top/left/right。

    用「全屏」减「工作区」算出来，不依赖任务栏样式（Win10/Win11 都适用）。
    自动隐藏时算不出来，返回 (None, "none")。
    """
    fl, ft, fr, fb = full_bounds()
    wl, wt, wr, wb = work_area()
    if fb - wb > 2 and abs(wt - ft) <= 4:
        return (fl, wb, fr, fb), "bottom"
    if wt - ft > 2:
        return (fl, ft, fr, wt), "top"
    if wl - fl > 2:
        return (fl, ft, wl, fb), "left"
    if fr - wr > 2:
        return (wr, ft, fr, fb), "right"
    return None, "none"


def clock_rect():
    """任务栏上「时间/日期」那块区域的物理像素矩形。

    Win11 把时钟放在任务栏最右端（竖排任务栏则在最下端），
    下课截图要求把这块裁掉，所以按比例留出一段。
    """
    rect, pos = taskbar_rect()
    if rect is None:
        return None
    l, t, r, b = rect
    w, h = r - l, b - t
    if pos in ("bottom", "top"):
        cw = max(int(h * 2.8), int(w * 0.10))
        return (r - cw, t, r, b)
    ch = max(int(w * 3.0), int(h * 0.30))
    return (l, b - ch, r, b)


def crop_taskbar(img):
    """从整屏图里裁出「任务栏 - 时间区域」。

    返回 (PIL 图, 说明)。自动隐藏或算不出来时，退回屏幕最底部一条。
    """
    rect, pos = taskbar_rect()
    fl, ft, fr, fb = full_bounds()
    if rect is None:
        h = max(48, int((fb - ft) * 0.06))
        rect, pos = (fl, fb - h, fr, fb), "bottom"
    l, t, r, b = rect
    clock = clock_rect()
    if clock is not None:
        if pos in ("bottom", "top"):
            r = max(l + 16, clock[0])
        else:
            b = max(t + 16, clock[1])
    box = (max(0, l), max(0, t), min(img.width, r), min(img.height, b))
    return img.crop(box), pos


# ---------------- 摄像头让出（课堂检测要拍照时，记录仪先松手） ----------------

def _req_file():
    return os.path.join(sub("运行状态"), "相机请求.json")


def camera_request(by="检测", hold_s=25.0):
    """登记「我要用摄像头」。记录仪看到后会释放设备。"""
    try:
        with open(_req_file(), "w", encoding="utf-8") as f:
            json.dump({"by": by, "ts": time.time(), "hold": hold_s}, f)
    except Exception:
        pass


def camera_release():
    try:
        os.remove(_req_file())
    except Exception:
        pass


def camera_requested():
    """记录仪用：现在有人要用摄像头吗（超时自动作废，避免死锁）。"""
    try:
        with open(_req_file(), "r", encoding="utf-8") as f:
            o = json.load(f)
        hold = float(o.get("hold") or 25.0)
        return (time.time() - float(o.get("ts") or 0)) < hold
    except Exception:
        return False


class camera_borrow:
    """借摄像头：先登记，等记录仪松手，用完自动归还。

    用法：with core.camera_borrow("课堂检测"): core.camera_grab(...)
    """

    def __init__(self, by="检测", wait=1.6):
        self.by = by
        self.wait = wait

    def __enter__(self):
        camera_request(self.by)
        time.sleep(self.wait)
        return self

    def __exit__(self, *a):
        camera_release()
        return False


# ---------------- 摄像头短视频（一键下课：拍照后录 15 秒） ----------------

def record_clip(path, seconds=15.0, fps=15, size=(1280, 720)):
    """用摄像头实时录一段（边读边写盘），返回 (帧数, 错误)。"""
    import cv2

    cap = _open_camera(size[0], size[1])
    if cap is None:
        return 0, "没有检测到摄像头（或被其它程序占用）"
    try:
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or size[0])
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or size[1])
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"),
                                 float(fps), (w, h))
        if not writer.isOpened():
            return 0, "无法创建视频文件"
        end = time.time() + float(seconds)
        nxt = time.time()
        frames = 0
        try:
            while time.time() < end:
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.02)
                    continue
                if time.time() < nxt:
                    continue
                if frame.shape[1] != w or frame.shape[0] != h:
                    frame = cv2.resize(frame, (w, h))
                writer.write(frame)
                frames += 1
                nxt += 1.0 / max(1.0, fps)
        finally:
            writer.release()
        return frames, None
    finally:
        try:
            cap.release()
        except Exception:
            pass


# ---------------- 记录清理 / 快捷方式 ----------------

def protect_file(path):
    """拒绝 Everyone / Administrators / Users 删除该文件（防直接删除）。"""
    try:
        import subprocess
        if not path or not os.path.isfile(path):
            return False
        for sid in ("*S-1-1-0", "*S-1-5-32-544", "*S-1-5-32-545"):
            subprocess.run(
                ["icacls", path, "/deny", sid + ":(DE,DC)"],
                capture_output=True, timeout=15,
                creationflags=0x08000000)
        return True
    except Exception:
        return False


def protect_dir(path):
    """拒绝 Everyone / Administrators / Users 删除该文件夹里的子项。"""
    try:
        import subprocess
        if not path or not os.path.isdir(path):
            return False
        for sid in ("*S-1-1-0", "*S-1-5-32-544", "*S-1-5-32-545"):
            subprocess.run(
                ["icacls", path, "/deny", sid + ":(DC)"],
                capture_output=True, timeout=15,
                creationflags=0x08000000)
        return True
    except Exception:
        return False


def clear_media():
    """一键清空图片/视频等留存文件（保留设置和座位图 JSON）。"""
    import shutil
    targets = [sub("课堂检测"), sub("迟到检测"), sub("下课拍照"),
               sub("下课截图"), sub("班级录像"), sub("上报记录")]
    keep = {"座位图.json"}
    removed = 0
    for base in targets:
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            if name in keep:
                continue
            p = os.path.join(base, name)
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
                removed += 1
            except Exception:
                pass
    log("清理", "一键清空媒体：%d 项" % removed)
    return removed


def prune_day_dirs(base, keep_days=2):
    """删掉「keep_days 天及以前」的日期目录（目录名 YYYY-MM-DD）。

    keep_days=2 表示只留今天和昨天。返回删掉的目录数。
    """
    import shutil
    cutoff = datetime.date.today() - datetime.timedelta(days=keep_days - 1)
    removed = 0
    try:
        names = os.listdir(base)
    except Exception:
        return 0
    for name in names:
        try:
            d = datetime.date.fromisoformat(name)
        except Exception:
            continue
        if d < cutoff:
            try:
                shutil.rmtree(os.path.join(base, name), ignore_errors=True)
                removed += 1
            except Exception:
                pass
    if removed:
        log("清理", "%s 删除 %d 个过期日期目录（早于 %s）" % (base, removed, cutoff))
    return removed


def create_shortcut(label, exe=None, args=""):
    """在桌面建一个指向本程序的快捷方式。返回 (ok, 说明)。

    用 WScript.Shell 建 .lnk（Windows 上没有更省事的原生接口）。
    """
    import subprocess
    import sys
    exe = exe or sys.executable
    target = '"%s"' % exe
    script = (
        "$w=New-Object -ComObject WScript.Shell;"
        "$p=Join-Path ([Environment]::GetFolderPath('Desktop')) '%s.lnk';"
        "$s=$w.CreateShortcut($p);"
        "$s.TargetPath=%s;"
        "$s.Arguments='%s';"
        "$s.WorkingDirectory='%s';"
        "$s.IconLocation=%s;"
        "$s.Save();"
        "Write-Output $p"
    ) % (label, target, args or "", os.path.dirname(exe), target)
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000)
        out = (r.stdout or "").strip().splitlines()
        if r.returncode == 0 and out:
            log("快捷方式", "已创建 %s" % out[-1])
            return True, out[-1]
        return False, (r.stderr or "").strip()[:120] or "创建失败"
    except Exception as e:
        return False, str(e)[:120]


def image_blank(img, mean_min=10.0, peak_min=25.0):
    """判断一张照片是不是「没画面」（镜头遮挡、没补光、摄像头没出图）。

    为什么要判：全黑照片交给 AI，它要么说看不到、要么瞎猜，
    两种都会让老师以为"班上很正常"。这里直接拦掉，提示去检查摄像头。
    返回 (是否空白, 平均亮度, 最高亮度)。
    """
    try:
        from PIL import ImageStat
        g = img.convert("L")
        mean = ImageStat.Stat(g).mean[0]
        peak = g.getextrema()[1]
        return (mean < mean_min or peak < peak_min), float(mean), int(peak)
    except Exception:
        return False, 0.0, 0
