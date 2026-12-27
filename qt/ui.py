"""界面基础：适配触屏大屏的原生外观。

触屏大屏（希沃一体机）要点：
- 目标尺寸 ≥ 44px（手指点击的舒适下限），主按钮 56~64px
- 控件之间留白充足，避免误触
- 字号偏大（11~13pt），保证后排看得清
- 图标用 SVG 矢量，4K 屏也清晰
"""
import os

import datetime

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QLinearGradient,
                          QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QSizePolicy, QStyleFactory,
                               QVBoxLayout, QWidget)

FONT_FAMILY = "Microsoft YaHei UI"

INK = "#1A1F29"
SUB = "#5C6675"
FAINT = "#8E98A8"
OK = "#12855C"
WARN = "#9A5B00"
DANGER = "#B3261E"
ACCENT = "#1F6FEB"
SURFACE = "#FFFFFF"
BORDER = "#D9DEE8"

# 触屏尺寸（手指点击的舒适下限 44px；这里取 48，但不再无脑放大，
# 否则窗口会占满屏幕，坐在远处反而够不着边角）
TOUCH = 44          # 最小触控高度
BTN_H = 48          # 普通按钮
BTN_H_LARGE = 54    # 主按钮
GAP = 10            # 控件间距
PAD = 14            # 窗口内边距
BASE_PT = 10.5      # 基础字号

# 设计基准屏幕（逻辑像素）。窗口尺寸按实际屏幕相对这个基准等比放大/缩小，
# 这样同一套代码在小屏（1280x619）和教室大屏（1920x1080 / 4K）都合适：
# 小屏不会溢出够不着，大屏不会小得看不清。
BASE_SCREEN_W = 1280
BASE_SCREEN_H = 700
SCALE_MIN = 0.85
SCALE_MAX = 1.45

_scale_cache = None


def sf():
    """当前屏幕的缩放系数（相对设计基准）。"""
    global _scale_cache
    if _scale_cache is not None:
        return _scale_cache
    # 允许用环境变量强制指定，便于在固定分辨率上验收大屏效果
    override = os.environ.get("SEEWO_SCALE")
    if override:
        try:
            _scale_cache = max(SCALE_MIN, min(SCALE_MAX, float(override)))
            return _scale_cache
        except Exception:
            pass
    try:
        avail = QGuiApplication.primaryScreen().availableGeometry()
        k = min(avail.width() / float(BASE_SCREEN_W), avail.height() / float(BASE_SCREEN_H))
    except Exception:
        k = 1.0
    _scale_cache = max(SCALE_MIN, min(SCALE_MAX, k))
    return _scale_cache


def sp(v):
    """按屏幕缩放一个像素值。"""
    return int(round(v * sf()))

# 只设颜色和字体族。
# 不要写 min-height / padding / font-size：Qt 样式表优先级高于 setMinimumHeight()
# 和 setFont()，写了会把代码里设的尺寸和字号悄悄改掉。
QSS = """
QWidget { font-family: "%(fam)s"; color: %(ink)s; }
QLabel#hint { color: %(faint)s; }
QListWidget { background: rgba(255,255,255,0.78); border: 1px solid #A9BDD8; border-radius: 8px; }
QListWidget::item { padding: 10px 8px; }
QListWidget::item:selected { background: #D9E8FF; color: %(ink)s; }
QPushButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:1 #DCE8F8);
    border: 1px solid #96AECF;
    border-radius: 9px;
}
QPushButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:1 #D2E3FA);
    border: 1px solid #6F9AD4;
}
QPushButton:pressed { background: #C4D9F5; border: 1px solid #5B87C4; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox,
QDoubleSpinBox, QTimeEdit {
    background: #FFFFFF;
    border: 1px solid #A9BDD8;
    border-radius: 8px;
}
QCheckBox { background: transparent; color: %(ink)s; }
QCheckBox:hover { background: rgba(255,255,255,0.55); border-radius: 6px; }
QCheckBox::indicator {
    border: 1px solid #8FA8CB;
    border-radius: 4px;
    background: #FFFFFF;
}
QCheckBox::indicator:checked { background: %(accent)s; border: 1px solid %(accent)s; }
QCheckBox::indicator:hover { border: 1px solid %(accent)s; }
QPushButton[tile="true"] {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #FFFFFF, stop:1 #E4EDFA);
    border: 1px solid #96AECF;
    border-radius: 10px;
    text-align: left;
    padding-left: 16px;
}
QPushButton[tile="true"]:hover { background: #F4F8FF; border-color: #6F9AD4; }
QPushButton[tile="true"]:pressed { background: #DCE8FA; }
""" % {"fam": FONT_FAMILY, "ink": INK, "faint": FAINT, "border": BORDER, "surface": SURFACE, "accent": ACCENT}


def apply_style(app):
    for want in ("windowsvista", "windows11", "Windows", "Fusion"):
        for n in QStyleFactory.keys():
            if n.lower() == want.lower():
                app.setStyle(n)
                break
        else:
            continue
        break
    f = QFont(FONT_FAMILY)
    f.setPointSizeF(BASE_PT)
    app.setFont(f)
    app.setStyleSheet(QSS)


def font(size_pt, bold=False):
    f = QFont(FONT_FAMILY)
    f.setPointSizeF(size_pt * sf())
    f.setBold(bold)
    return f


def label(text="", size=None, bold=False, color=None, name=None):
    l = QLabel(text)
    l.setFont(font(size if size else BASE_PT, bold))
    if color:
        l.setStyleSheet("color: %s;" % color)
    if name:
        l.setObjectName(name)
    return l


def button(text, primary=False, w=None, h=BTN_H, icon_name=None, icon_color=None,
           icon_size=24, size=None):
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    b.setMinimumHeight(sp(h))
    b.setFont(font(size if size else BASE_PT, primary))
    if w:
        b.setFixedWidth(sp(w))
    if icon_name:
        import icons
        # 原生样式下主按钮仍是浅灰底，白色图标会看不见 —— 一律用主色描边
        col = icon_color or ACCENT
        px = sp(icon_size)
        b.setIcon(icons.icon(icon_name, px, col))
        b.setIconSize(QSize(px, px))
    if primary:
        b.setDefault(True)
    return b


def tile_button(text, sub="", icon_name=None, w=None, h=96, size=13):
    """大屏用的方形功能块：上面图标，下面文字。"""
    b = QPushButton()
    b.setProperty("tile", "true")
    b.setCursor(Qt.PointingHandCursor)
    b.setMinimumHeight(h)
    if w:
        b.setFixedWidth(w)
    b.setText(("  " + text) if not icon_name else text)
    b.setFont(font(size, True))
    if icon_name:
        import icons
        b.setIcon(icons.icon(icon_name, 40, "#2B3A55"))
        b.setIconSize(__import__("PySide6.QtCore", fromlist=["QSize"]).QSize(40, 40))
    if sub:
        b.setToolTip(sub)
    return b


class _BoxCanvas(QWidget):
    """显示图片，支持鼠标拖拽框选；网格坐标与云端送图一致 A-H / 1-8。"""

    def __init__(self, img, parent=None):
        super().__init__(parent)
        self._img = img.convert("RGB")
        iw, ih = self._img.size
        qimg = QImage(self._img.tobytes("raw", "RGB"), iw, ih, iw * 3,
                      QImage.Format_RGB888)
        self._qimg = qimg.copy()
        self._start = None
        self._sel = None
        self.on_change = None
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setMinimumSize(320, 240)

    def _img_rect(self):
        iw, ih = self._img.size
        aw, ah = max(1, self.width() - 8), max(1, self.height() - 8)
        s = min(aw / float(iw), ah / float(ih))
        w, h = int(iw * s), int(ih * s)
        return QRect((self.width() - w) // 2, (self.height() - h) // 2, w, h)

    def _to_img(self, pos):
        r = self._img_rect()
        if not r.contains(pos):
            return None
        iw, ih = self._img.size
        x = int((pos.x() - r.x()) * iw / float(max(1, r.width())))
        y = int((pos.y() - r.y()) * ih / float(max(1, r.height())))
        return QPoint(max(0, min(iw - 1, x)), max(0, min(ih - 1, y)))

    def selection(self):
        if self._sel is None:
            return None
        s = self._sel.normalized().intersected(
            QRect(0, 0, self._img.size[0], self._img.size[1]))
        if s.width() < 4 or s.height() < 4:
            return None
        return s

    def grid_label(self):
        s = self.selection()
        if s is None:
            return ""
        iw, ih = self._img.size
        c = min(7, int((s.x() + s.width() / 2.0) * 8 / iw))
        r = min(7, int((s.y() + s.height() / 2.0) * 8 / ih))
        return "ABCDEFGH"[c] + str(r + 1)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#101820"))
        r = self._img_rect()
        p.drawImage(r, self._qimg)

        # 与云端图一致的网格
        p.setPen(QPen(QColor(0, 255, 200, 105), 1))
        for i in range(1, 8):
            x = r.x() + int(r.width() * i / 8.0)
            p.drawLine(x, r.y(), x, r.bottom())
        for j in range(1, 8):
            y = r.y() + int(r.height() * j / 8.0)
            p.drawLine(r.x(), y, r.right(), y)
        p.setFont(font(9, True))
        for i, ch in enumerate("ABCDEFGH"):
            x = r.x() + int((i + 0.5) * r.width() / 8.0)
            p.setPen(QColor(0, 0, 0, 220))
            p.drawText(x - 5, r.y() + 18, ch)
            p.setPen(QColor(255, 235, 0))
            p.drawText(x - 6, r.y() + 17, ch)
        for j in range(8):
            y = r.y() + int((j + 0.5) * r.height() / 8.0)
            p.setPen(QColor(0, 0, 0, 220))
            p.drawText(r.x() + 5, y + 5, str(j + 1))
            p.setPen(QColor(255, 235, 0))
            p.drawText(r.x() + 4, y + 4, str(j + 1))

        s = self.selection()
        if s is not None:
            iw, ih = self._img.size
            dr = QRect(r.x() + int(s.x() * r.width() / float(iw)),
                       r.y() + int(s.y() * r.height() / float(ih)),
                       max(2, int(s.width() * r.width() / float(iw))),
                       max(2, int(s.height() * r.height() / float(ih))))
            p.setPen(QPen(QColor("#FF3B30"), 2))
            p.setBrush(QColor(255, 59, 48, 42))
            p.drawRect(dr)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            pt = self._to_img(e.position().toPoint())
            if pt is not None:
                self._start = pt
                self._sel = QRect(pt, pt)
                self.update()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._start is not None:
            pt = self._to_img(e.position().toPoint())
            if pt is not None:
                self._sel = QRect(self._start, pt)
                self.update()
                if self.on_change:
                    self.on_change()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._start is not None:
            pt = self._to_img(e.position().toPoint())
            if pt is not None:
                self._sel = QRect(self._start, pt)
            self._start = None
            self.update()
            if self.on_change:
                self.on_change()
        super().mouseReleaseEvent(e)


class ImageBoxViewer(QDialog):
    """双击图片打开的查看器：拖拽框选嫌疑人，可保存特写或带框标注。"""

    def __init__(self, parent, src):
        super().__init__(parent)
        from PIL import Image
        self.setWindowTitle("图片 · 框选嫌疑人")
        self.setModal(True)
        self._src_path = src if isinstance(src, str) else None
        self._img = (Image.open(src) if self._src_path else src).convert("RGB")
        self.saved_path = None
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(int(scr.width() * 0.9), int(scr.height() * 0.86))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(sp(8), sp(8), sp(8), sp(8))
        lay.setSpacing(sp(6))
        self.canvas = _BoxCanvas(self._img)
        self.canvas.on_change = self._update_info
        lay.addWidget(self.canvas, 1)
        bar = QHBoxLayout()
        bar.setSpacing(sp(8))
        self.info = label("拖动鼠标框选嫌疑人", 10, False, FAINT)
        bar.addWidget(self.info, 1)
        self.crop_btn = button("保存框选", w=104, h=BTN_H - 14, size=10)
        self.crop_btn.clicked.connect(self._save_crop)
        self.mark_btn = button("保存标注", w=104, h=BTN_H - 14, size=10)
        self.mark_btn.clicked.connect(self._save_marked)
        self.close_btn = button("关闭", w=80, h=BTN_H - 14, size=10)
        self.close_btn.clicked.connect(self.accept)
        for b in (self.crop_btn, self.mark_btn, self.close_btn):
            bar.addWidget(b)
        lay.addLayout(bar)

    def _update_info(self):
        s = self.canvas.selection()
        if s is None:
            self.info.setText("拖动鼠标框选嫌疑人")
        else:
            self.info.setText("框选 %d×%d 像素 · 网格 %s" % (
                s.width(), s.height(), self.canvas.grid_label()))

    def _out_path(self, suffix):
        g = self.canvas.grid_label() or "框选"
        stamp = datetime.datetime.now().strftime("%H%M%S")
        if self._src_path:
            d = os.path.dirname(self._src_path)
            base = os.path.splitext(os.path.basename(self._src_path))[0]
        else:
            import core
            d = core.sub("课堂检测")
            base = "截图"
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "%s_%s_%s_%s.png" % (base, suffix, g, stamp))

    def _save_crop(self):
        s = self.canvas.selection()
        if s is None:
            self.info.setText("请先拖动框选")
            return
        pad = max(8, min(s.width(), s.height()) // 10)
        iw, ih = self._img.size
        box = (max(0, s.x() - pad), max(0, s.y() - pad),
               min(iw, s.right() + pad), min(ih, s.bottom() + pad))
        path = self._out_path("框选")
        self._img.crop(box).save(path, "PNG")
        self.saved_path = path
        self.info.setText("已保存框选：" + os.path.basename(path))

    def _save_marked(self):
        s = self.canvas.selection()
        if s is None:
            self.info.setText("请先拖动框选")
            return
        from PIL import ImageDraw, ImageFont
        try:
            import core
            im = core.grid_overlay(self._img)
        except Exception:
            im = self._img.copy()
        d = ImageDraw.Draw(im)
        iw, ih = im.size
        lw = max(3, iw // 350)
        d.rectangle([s.x(), s.y(), s.right(), s.bottom()],
                    outline=(255, 40, 40), width=lw)
        text = self.canvas.grid_label()
        try:
            f = ImageFont.truetype("arialbd.ttf", max(18, ih // 32))
        except Exception:
            f = ImageFont.load_default()
        d.text((s.x() + 4, max(0, s.y() - max(18, ih // 30))), text,
               font=f, fill=(255, 235, 0), stroke_width=2, stroke_fill=(0, 0, 0))
        path = self._out_path("标注")
        im.save(path, "PNG")
        self.saved_path = path
        self.info.setText("已保存标注：" + os.path.basename(path))


def image_viewer(parent, src):
    """src 可以是图片路径或 PIL.Image；返回保存的文件路径（没保存为 None）。"""
    dlg = ImageBoxViewer(parent, src)
    dlg.exec()
    return dlg.saved_path


def show_image(parent, pil_img, title="原图（仅内存）"):
    """把内存里的 PIL 图片用一个对话框显示（不落盘）。"""
    from PySide6.QtGui import QGuiApplication, QImage, QPixmap
    from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout
    img = pil_img.convert("RGB")
    qimg = QImage(img.tobytes("raw", "RGB"), img.width, img.height,
                  img.width * 3, QImage.Format_RGB888)
    pm = QPixmap.fromImage(qimg.copy())
    scr = QGuiApplication.primaryScreen().availableGeometry()
    pm = pm.scaled(int(scr.width() * 0.9), int(scr.height() * 0.85),
                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QVBoxLayout(dlg)
    lab = QLabel()
    lab.setPixmap(pm)
    lay.addWidget(lab)
    dlg.exec()


def section(title):
    """设置中心分组标题：细色条 + 标题，替代一堆横线。"""
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(sp(8))
    bar = QFrame()
    bar.setFixedWidth(sp(4))
    bar.setFixedHeight(sp(16))
    bar.setStyleSheet("background: %s; border-radius: 2px;" % ACCENT)
    lay.addWidget(bar)
    lay.addWidget(label(title, 12, True, INK))
    lay.addStretch(1)
    return w


def table_frame(table):
    """给 QTableWidget 套半透明圆角容器，四角真正圆滑。"""
    frame = QFrame()
    frame.setObjectName("tableFrame")
    frame.setStyleSheet(
        "QFrame#tableFrame { background: rgba(255,255,255,0.72);"
        " border: 1px solid rgba(255,255,255,0.95); border-radius: 12px; }")
    lay = QVBoxLayout(frame)
    m = sp(6)
    lay.setContentsMargins(m, m, m, m)
    lay.addWidget(table)
    table.setStyleSheet(
        "QTableWidget { background: transparent; border: 0;"
        " gridline-color: #E6EBF3; border-radius: 8px; }"
        "QTableWidget::item { padding: 3px 5px; }"
        "QHeaderView::section { background: rgba(232,240,250,0.85);"
        " border: 0; border-bottom: 1px solid #D9DEE8; padding: 5px; }")
    return frame


def hline():
    f = QFrame()
    f.setFrameShape(QFrame.HLine)
    f.setStyleSheet("color: %s;" % BORDER)
    return f


class Win(QWidget):
    """普通窗口（系统原生标题栏），只负责排版。

    自动适配屏幕：窗口尺寸永远不超过可用区域的 92%×86%。
    触屏大屏上如果窗口占满全屏，用户就得站起来够边角的按钮，
    所以这里强制留出余量，并把窗口居中。
    """

    _deliver = Signal(object)
    MAX_W_RATIO = 0.92
    MAX_H_RATIO = 0.82

    def __init__(self, title, w, h, scroll=False):
        super().__init__()
        self.setWindowTitle(title)
        k = sf()
        self.resize(int(round(w * k)), int(round(h * k)))
        if scroll:
            # 设置项多，屏幕一矮两行就会压在一起叠字；套一层滚动区，
            # 内容再长也只是多一根滚动条，不会重叠也不会挡住按钮。
            holder = QWidget()
            self.body = QVBoxLayout(holder)
            area = QScrollArea()
            area.setWidget(holder)
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            area.setStyleSheet("QScrollArea, QScrollArea QWidget"
                               "{background: transparent;}")
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            outer.addWidget(area)
            self._scroll = area
        else:
            self.body = QVBoxLayout(self)
            self._scroll = None
        m = sp(PAD)
        self.body.setContentsMargins(m, m - sp(4), m, m)
        self.body.setSpacing(sp(GAP))
        self._deliver.connect(self._run_delivered)
        self._fit_to_screen()
        self.center_on_screen()

    def paintEvent(self, e):
        """液态玻璃底：冷色渐变 + 半透明圆角面板 + 高光细边。"""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        g = QLinearGradient(0, 0, self.width(), self.height())
        g.setColorAt(0, QColor("#E8F0FA"))
        g.setColorAt(1, QColor("#F8FAFD"))
        p.fillRect(self.rect(), g)
        m = sp(5)
        r = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        p.fillPath(path, QColor(255, 255, 255, 168))
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.2))
        p.drawPath(path)
        super().paintEvent(e)

    def _fit_to_screen(self):
        """把窗口夹进屏幕可用区域，保证任何按钮都够得着。"""
        avail = QGuiApplication.primaryScreen().availableGeometry()
        max_w = int(avail.width() * self.MAX_W_RATIO)
        max_h = int(avail.height() * self.MAX_H_RATIO)
        w = min(self.width(), max_w)
        h = min(self.height(), max_h)
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
            self.setMinimumSize(min(w, 320), min(h, 260))

    def showEvent(self, e):
        self._fit_to_screen()
        self.center_on_screen()
        super().showEvent(e)

    def _run_delivered(self, fn):
        try:
            fn()
        except RuntimeError:
            pass

    def center_on_screen(self):
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.move(scr.center().x() - self.width() // 2,
                  scr.center().y() - self.height() // 2)

    def hint(self, text=""):
        l = label(text, 10, False, FAINT, "hint")
        l.setWordWrap(True)
        return l

    def row(self, *widgets, h=None, spacing=GAP):
        """把一行控件包进固定高度容器。

        必须包：直接把 QHBoxLayout 塞进竖直布局，多余高度会分给这一行，
        QLabel 被撑高后对齐会把文字画到别处。
        """
        lay = QHBoxLayout()
        lay.setSpacing(sp(spacing))
        for item in widgets:
            if item is None:
                lay.addStretch(1)
            elif isinstance(item, int):
                lay.addSpacing(item)
            else:
                lay.addWidget(item)
        return self._wrap(lay, h)

    @staticmethod
    def _wrap(layout, h=None):
        from PySide6.QtWidgets import QWidget
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        if h:
            w.setFixedHeight(sp(h))
        return w

    def fit_height(self, extra=0):
        self.setFixedHeight(self.body.sizeHint().height() + extra)

    def bg(self, work, done=None):
        """后台线程跑 work()，结果通过信号送回主线程（窗口关闭后自动丢弃）。"""
        import threading
        import core

        def runner():
            try:
                r = work()
            except Exception:
                core.log_exception("后台任务")
                return
            if done is not None:
                try:
                    self._deliver.emit(lambda: done(r))
                except Exception:
                    pass

        threading.Thread(target=runner, daemon=True).start()
