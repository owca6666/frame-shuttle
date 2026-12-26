import sys

from PySide6.QtWidgets import QApplication

from frameshuttle.ui import Window

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("Frame Shuttle")
    window = Window()
    window.show()
    sys.exit(app.exec())
