import os
import sys

from PySide6.QtWidgets import QApplication

from frameshuttle import extras
from frameshuttle.ui import Window


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Frame Shuttle")
    paths = [os.path.abspath(p) for p in sys.argv[1:] if os.path.exists(p)]  # from Explorer's "Send to"
    lock = extras.claim(paths)
    if lock is None:
        return 0
    window = Window()
    server = extras.listen(window, window.receive)  # noqa: F841 - kept alive while the window is open
    window.show()
    if paths:
        window.receive(paths)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
