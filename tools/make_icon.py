"""Draw the app icon: a Steam Frame style headset seen from the front, with transfer arrows."""
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPolygonF)

app = QGuiApplication([])


def arrow(p, x, y, d):
    p.drawRect(QRectF(x - 6, y - 20, 12, 40))
    tip = y + 30 * d
    p.drawPolygon(QPolygonF([QPointF(x, tip), QPointF(x - 19, tip - 24 * d), QPointF(x + 19, tip - 24 * d)]))


def draw(size):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 256, size / 256)
    small = size <= 32

    p.setPen(Qt.NoPen)
    back = QLinearGradient(0, 0, 0, 256)
    back.setColorAt(0, QColor("#4c8dff"))
    back.setColorAt(1, QColor("#1f55c9"))
    p.setBrush(back)
    p.drawRoundedRect(QRectF(4, 4, 248, 248), 54, 54)

    # Head strap: over the top, and a stub at each side.
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("#dfe6f2"), 16, Qt.SolidLine, Qt.RoundCap))
    strap = QPainterPath(QPointF(62, 100))
    strap.cubicTo(74, 26, 182, 26, 194, 100)
    p.drawPath(strap)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#dfe6f2"))
    p.drawRoundedRect(QRectF(14, 112, 26, 50), 11, 11)
    p.drawRoundedRect(QRectF(216, 112, 26, 50), 11, 11)

    # Visor, with a notch for the nose.
    v = QPainterPath(QPointF(66, 82))
    v.lineTo(190, 82)
    v.cubicTo(216, 82, 230, 98, 230, 124)
    v.lineTo(230, 156)
    v.cubicTo(230, 186, 214, 202, 188, 202)
    v.cubicTo(164, 202, 154, 198, 146, 186)
    v.cubicTo(138, 173, 118, 173, 110, 186)
    v.cubicTo(102, 198, 92, 202, 68, 202)
    v.cubicTo(42, 202, 26, 186, 26, 156)
    v.lineTo(26, 124)
    v.cubicTo(26, 98, 40, 82, 66, 82)
    face = QLinearGradient(0, 82, 0, 202)
    face.setColorAt(0, QColor("#2b303b"))
    face.setColorAt(1, QColor("#0d0f14"))
    p.setBrush(face)
    p.drawPath(v)

    if not small:  # tracking cameras at the corners; just specks at small sizes
        for x, y in ((52, 106), (204, 106), (52, 174), (204, 174)):
            p.setBrush(QColor("#5b6475"))
            p.drawEllipse(QPointF(x, y), 9, 9)
            p.setBrush(QColor("#0a0c10"))
            p.drawEllipse(QPointF(x, y), 5, 5)

    p.setBrush(QColor("#7db2ff"))
    arrow(p, 104, 132, 1)
    arrow(p, 152, 132, -1)
    p.end()
    return img


def png(img):
    buffer = QBuffer()
    buffer.open(QBuffer.WriteOnly)
    img.save(buffer, "PNG")
    return bytes(buffer.data())


out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "frameshuttle"
(out / "icon.png").write_bytes(png(draw(256)))
# One drawing per size, so Windows never has to shrink the big one.
sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
images = [png(draw(s)) for s in sizes]
data, offset = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
for s, image in zip(sizes, images):
    data += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(image), offset)
    offset += len(image)
(out / "icon.ico").write_bytes(data + b"".join(images))
