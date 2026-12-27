"""快速抓屏（GDI StretchBlt 一次完成抓取+缩放），用于录屏。"""
import ctypes
import ctypes.wintypes as wt

import numpy as np

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.StretchBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]


class Grabber:
    """复用一个内存 DC，反复抓同一块区域，速度很快。"""

    def __init__(self):
        self.hdc_screen = user32.GetDC(None)
        self.hdc_mem = gdi32.CreateCompatibleDC(self.hdc_screen)
        self._size = None
        self._hbmp = None
        self._old = None
        self._buf = None

    def _ensure(self, w, h):
        if self._size == (w, h):
            return
        self._release_bitmap()
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h          # 负数 = 自上而下，省一次翻转
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0      # BI_RGB
        buf = ctypes.c_void_p()
        self._hbmp = gdi32.CreateDIBSection(self.hdc_screen, ctypes.byref(bi), DIB_RGB_COLORS,
                                           ctypes.byref(buf), None, 0)
        self._old = gdi32.SelectObject(self.hdc_mem, self._hbmp)
        self._buf = buf
        self._size = (w, h)

    def grab_bgra(self, box, out_width):
        """返回 (H,W,4) uint8 的 BGRA（自上而下）。"""
        l, t, r, b = box
        sw, sh = r - l, b - t
        tw = out_width - (out_width % 2)
        th = int(round(sh * tw / float(sw)))
        th -= th % 2
        tw = max(2, tw)
        th = max(2, th)
        self._ensure(tw, th)
        gdi32.StretchBlt(self.hdc_mem, 0, 0, tw, th, self.hdc_screen, l, t, sw, sh, SRCCOPY)
        raw = ctypes.string_at(self._buf, tw * th * 4)
        arr = np.frombuffer(raw, dtype=np.uint8).reshape(th, tw, 4)
        return arr

    def grab_bgr(self, box, out_width):
        return self.grab_bgra(box, out_width)[:, :, :3]

    def _release_bitmap(self):
        try:
            if self._old:
                gdi32.SelectObject(self.hdc_mem, self._old)
                self._old = None
            if self._hbmp:
                gdi32.DeleteObject(self._hbmp)
                self._hbmp = None
        except Exception:
            pass
        self._size = None

    def close(self):
        self._release_bitmap()
        try:
            if self.hdc_mem:
                gdi32.DeleteDC(self.hdc_mem)
                self.hdc_mem = None
        except Exception:
            pass
        try:
            if self.hdc_screen:
                user32.ReleaseDC(None, self.hdc_screen)
                self.hdc_screen = None
        except Exception:
            pass
