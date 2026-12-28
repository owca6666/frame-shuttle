"""Loads small pictures of headset images in the background, newest request first."""
import posixpath
import threading

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

IMAGES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff")
SIZE = QSize(96, 60)
LIMIT = 40_000_000  # don't fetch enormous images just for a preview
KEEP = 1000


def previewable(entry):
    return not entry.is_dir and entry.name.lower().endswith(IMAGES) and 0 < entry.size <= LIMIT


def decode(data):
    """A small QImage, or None. Asks the decoder for a small image, which is much faster for JPEG."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > 384 or size.height() > 384):
        reader.setScaledSize(size.scaled(384, 384, Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        return None
    return image.scaled(SIZE * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class Previews(QObject):
    ready = Signal(object, QImage)  # Entry, picture

    def __init__(self, frame, parent):
        super().__init__(parent)
        self.frame = frame
        self.cache = {}  # key -> QImage, or None if it can't be shown
        self._wanted = []
        self._wake = threading.Condition()
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def key(e):
        return e.path, e.size, e.mtime

    def get(self, entry):
        return self.cache.get(self.key(entry))

    def want(self, entries):
        """Replace what's queued: only what is on screen now matters."""
        with self._wake:
            self._wanted = [e for e in entries if self.key(e) not in self.cache]
            self._wake.notify()

    def _loop(self):
        sftp = None
        while True:
            with self._wake:
                while not self._wanted:
                    self._wake.wait()
                entry = self._wanted.pop(0)
            try:
                if sftp is None or sftp.get_channel().closed:
                    sftp = self.frame.sftp()
                image = decode(self._read(sftp, entry))
            except (FileNotFoundError, PermissionError):
                image = None
            except Exception:  # connection trouble: try again when next asked
                sftp = None
                continue
            while len(self.cache) >= KEEP:
                self.cache.pop(next(iter(self.cache)))
            self.cache[self.key(entry)] = image
            if image:
                try:
                    self.ready.emit(entry, image)
                except RuntimeError:  # the window has gone
                    return

    def _read(self, sftp, entry):
        # Steam keeps a small copy of each screenshot beside it.
        folder, name = posixpath.split(entry.path)
        if posixpath.basename(folder) == "screenshots":
            try:
                with sftp.open(posixpath.join(folder, "thumbnails", name), "rb") as f:
                    if data := f.read(LIMIT):
                        return data
            except OSError:
                pass
        with sftp.open(entry.path, "rb") as f:
            f.prefetch(entry.size, 64)
            return f.read(entry.size)
