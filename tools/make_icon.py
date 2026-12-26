"""Draw the app icon: a headset visor with arrows going in and out."""
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPolygonF

app = QGuiApplication([])
img = QImage(256, 256, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
p.setPen(Qt.NoPen)
p.setBrush(QColor("#2f6fed"))
p.drawRoundedRect(QRectF(8, 8, 240, 240), 54, 54)
p.setBrush(QColor("white"))
p.drawRoundedRect(QRectF(36, 78, 184, 100), 42, 42)
p.setBrush(QColor("#2f6fed"))
for x, d in ((94, 1), (162, -1)):
    y = 128
    p.drawRect(QRectF(x - 7, y - 26, 14, 52))
    tip = y + 34 * d
    p.drawPolygon(QPolygonF([QPointF(x, tip), QPointF(x - 22, tip - 26 * d), QPointF(x + 22, tip - 26 * d)]))
p.end()
out = Path(__file__).parent.parent / "frameshuttle"
assert img.save(str(out / "icon.png")) and img.save(str(out / "icon.ico"))
