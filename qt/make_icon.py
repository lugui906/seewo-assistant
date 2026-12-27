"""生成 app.ico（代码画「希」字图标，多尺寸）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QApplication


def make(size):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    k = size / 256.0
    path = QPainterPath()
    path.addRoundedRect(QRectF(8 * k, 8 * k, 240 * k, 240 * k), 58 * k, 58 * k)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#3B6EF6"))
    grad.setColorAt(1.0, QColor("#7C4DFF"))
    p.fillPath(path, grad)
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(int(150 * k))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pm.rect(), Qt.AlignCenter, "希")
    p.end()
    return pm


def main():
    app = QApplication(sys.argv[:1])
    here = os.path.dirname(os.path.abspath(__file__))
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    pms = {s: make(s) for s in sizes}

    # 用 PNG 数据组装多尺寸 ICO
    import struct
    import io
    from PySide6.QtCore import QBuffer, QByteArray
    pngs = []
    for s in sizes:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.WriteOnly)
        pms[s].save(buf, "PNG")
        buf.close()
        pngs.append(bytes(ba))

    out = io.BytesIO()
    out.write(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + 16 * len(sizes)
    for s, data in zip(sizes, pngs):
        out.write(struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    for data in pngs:
        out.write(data)

    path = os.path.join(here, "app.ico")
    with open(path, "wb") as f:
        f.write(out.getvalue())
    print("ico:", path, os.path.getsize(path), "bytes,", len(sizes), "sizes")

    pms[256].save(os.path.join(here, "app.png"), "PNG")


if __name__ == "__main__":
    main()
