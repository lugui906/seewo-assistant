"""SVG 图标：从 icons/*.svg 读入并渲染成 QIcon / QPixmap。

用 SVG 而不是位图的原因：大屏设备（希沃一体机常见 4K / 高 DPI）下
矢量图放大依然清晰，同一份资源在 1080p 触屏和 4K 屏上都对。
"""
import os

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")
_cache = {}
_svg_cache = {}


def _read(name):
    if name in _svg_cache:
        return _svg_cache[name]
    path = os.path.join(ICON_DIR, name + ".svg")
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception:
        data = None
    _svg_cache[name] = data
    return data


def renderer(name):
    data = _read(name)
    if not data:
        return None
    r = QSvgRenderer(QByteArray(data))
    return r if r.isValid() else None


def tinted_svg(name, color):
    """把 SVG 里的默认描边替换成指定颜色（保持线条风格）。"""
    data = _read(name)
    if not data:
        return None
    text = data.decode("utf-8")
    text = text.replace("#2B3A55", color)
    return QByteArray(text.encode("utf-8"))


def pixmap(name, size=28, color=None):
    """渲染成 pixmap；color 会覆盖 SVG 里的主描边色。"""
    key = (name, size, color)
    if key in _cache:
        return _cache[key]
    data = _read(name)
    if not data:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        _cache[key] = pm
        return pm
    if color:
        data = tinted_svg(name, color)
    r = QSvgRenderer(QByteArray(data))
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if r.isValid():
        r.render(p, QRectF(0, 0, size * dpr, size * dpr))
    p.end()
    pm.setDevicePixelRatio(dpr)
    _cache[key] = pm
    return pm


def icon(name, size=28, color=None):
    key = ("icon", name, size, color)
    if key in _cache:
        return _cache[key]
    ic = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        pm = pixmap(name, max(size, s), color)
        if not pm.isNull():
            ic.addPixmap(pm)
    if ic.isNull():
        ic = QIcon()
    _cache[key] = ic
    return ic


def available():
    try:
        return sorted(f[:-4] for f in os.listdir(ICON_DIR) if f.endswith(".svg"))
    except Exception:
        return []
