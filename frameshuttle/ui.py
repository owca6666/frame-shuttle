"""The window: a connect page, and a browser for the headset you drag files in and out of."""
import datetime
import posixpath
import socket
import tempfile
import threading
import time
from pathlib import Path

import paramiko
from PySide6.QtCore import QEventLoop, QObject, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QShortcut, QStandardItem, QStandardItemModel)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar,
    QPushButton, QSpinBox, QStackedWidget, QStyle, QTreeView, QVBoxLayout, QWidget)

from . import __version__, dragout, extras
from .engine import Frame, HostKeyChanged, NeedPassword, Seen, Settings, discover, human, windows_name
from .previews import SIZE, Previews, previewable
from .transfers import FAILED, Transfers

STYLE = """
#title { font-size: 24px; font-weight: 600; }
#hint { color: palette(placeholder-text); }
#error { color: #d9534f; }
#card { border: 1px solid palette(mid); border-radius: 10px; }
QPushButton { padding: 6px 14px; }
QLineEdit, QSpinBox { padding: 2px 5px; min-height: 26px; }
QTreeView, QListWidget { border: 1px solid palette(mid); border-radius: 6px; }
QTreeView::item { height: 28px; }
QListWidget::item { height: 32px; padding-left: 6px; }
#card QListWidget::item { height: 24px; }
#notice { background: palette(highlight); }
#notice QLabel { color: palette(highlighted-text); }
QTreeView[dropping="true"] { border: 2px solid palette(highlight); }
"""


class Bridge(QObject):
    """Carries results from worker threads to the UI thread."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn())

    def run(self, work, ok, failed):
        def body():
            try:
                result = work()
            except Exception as e:
                self.call.emit(lambda e=e: failed(e))
            else:
                self.call.emit(lambda: ok(result))
        threading.Thread(target=body, daemon=True).start()


def explain(e):
    if isinstance(e, socket.gaierror):
        return "Can't find a headset with that name. Check it's awake and on this network, or enter its IP address."
    if isinstance(e, (TimeoutError, ConnectionRefusedError)):
        return "The headset isn't answering. Wake it up, and check that Developer Mode is on."
    if isinstance(e, PermissionError):
        return "The headset doesn't allow changes there. Try a folder inside Home."
    if isinstance(e, (EOFError, ConnectionError, paramiko.SSHException)):
        return "The connection to the headset was lost."
    return str(e) or type(e).__name__


HINT = "Drop files here to send them to the headset. Drag files out to copy them to this PC."


def framed(pixmap, size=SIZE):
    """Centre a picture on a fixed-size canvas, so names line up whatever the picture's shape."""
    ratio = 2
    canvas = QPixmap(size * ratio)
    canvas.fill(Qt.transparent)
    fitted = pixmap.scaled(size * ratio, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    painter = QPainter(canvas)
    painter.drawPixmap((canvas.width() - fitted.width()) // 2, (canvas.height() - fitted.height()) // 2, fitted)
    painter.end()
    canvas.setDevicePixelRatio(ratio)
    return QIcon(canvas)


class FileView(QTreeView):
    dropped = Signal(list, object)  # local paths, folder Entry or None
    drag_error = Signal(str)

    def __init__(self, frame):
        super().__init__()
        self.frame = frame
        self.setRootIsDecorated(False)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setAccessibleName("Files on the headset")

    def entry(self, index):
        return self.model().item(index.row(), 0).data(Qt.UserRole) if index.isValid() else None

    def selected(self):
        return [self.entry(i) for i in self.selectionModel().selectedRows()]

    def startDrag(self, actions):
        if entries := self.selected():
            dragout.drag(self.frame, entries, self.drag_error.emit)

    def _glow(self, on):
        self.setProperty("dropping", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if any(u.isLocalFile() for u in e.mimeData().urls()):
            self._glow(True)
            self._accept(e)
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        index = self.indexAt(e.position().toPoint())
        entry = self.entry(index)
        if entry and entry.is_dir:
            self.setCurrentIndex(index)
        else:
            self.clearSelection()
        self._accept(e)

    def _accept(self, e):
        e.setDropAction(Qt.CopyAction)  # never "move": that would delete the PC copy
        e.accept()

    def dragLeaveEvent(self, e):
        self._glow(False)

    def dropEvent(self, e):
        self._glow(False)
        entry = self.entry(self.indexAt(e.position().toPoint()))
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        self._accept(e)
        self.dropped.emit(paths, entry if entry and entry.is_dir else None)


class ConnectPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_ = window
        data = window.settings.data
        self.host = QLineEdit(data["host"])
        self.port = QSpinBox(minimum=1, maximum=65535, value=data["port"])
        self.user = QLineEdit(data["user"])
        self.password = QLineEdit(echoMode=QLineEdit.Password)
        self.password.setPlaceholderText("Leave empty if this PC is remembered")
        self.remember = QCheckBox("Remember this PC", checked=data["remember"])
        self.remember.setToolTip("Adds a key for this app to the headset. Your password is never saved.")
        self.button = QPushButton("Connect", default=True)
        self.button.clicked.connect(self.submit)
        self.find = QPushButton("Find headsets")
        self.find.clicked.connect(self.search)
        self.message = QLabel(objectName="error", wordWrap=True)
        for field in (self.host, self.user, self.password):
            field.textEdited.connect(lambda _: window.stop_retrying())
            field.returnPressed.connect(self.submit)

        address = QHBoxLayout()
        address.addWidget(self.host, 1)
        address.addWidget(self.port)
        address.addWidget(self.find)
        form = QFormLayout(verticalSpacing=12, horizontalSpacing=14)
        form.addRow("Name or IP address", address)
        form.addRow("Username", self.user)
        form.addRow("Password", self.password)
        form.addRow("", self.remember)
        help_ = QLabel("<b>First time?</b> On the headset, open Steam Settings › System and turn on "
                       "<b>Enable Developer Mode</b>. Then open Developer and choose <b>Set User Password</b>. "
                       "Keep the headset awake and on the same network as this PC.",
                       objectName="hint", wordWrap=True)
        card = QFrame(objectName="card")
        card.setMaximumWidth(600)
        box = QVBoxLayout(card, spacing=16)
        box.setContentsMargins(28, 28, 28, 28)
        box.addWidget(QLabel("Connect to your Steam Frame", objectName="title"))
        box.addLayout(form)
        box.addWidget(self.message)
        box.addWidget(self.button, alignment=Qt.AlignRight)
        box.addWidget(help_)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 6)
        row.addStretch(1)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)
        self.message.hide()

    def say(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def submit(self):
        self.attempt(False)

    def attempt(self, trust, quiet=False):
        """`quiet` is an automatic reconnect: the message on screen stays unless you're needed."""
        w = self.window_
        host, user = self.host.text().strip(), self.user.text().strip()
        if not host or not user:
            return self.say("Enter the headset's name or IP address, and the username.")
        port, password, remember = self.port.value(), self.password.text(), self.remember.isChecked()
        if not quiet:
            self.say("")
        self.busy(True, "Reconnecting…" if quiet else "Connecting…")

        def ok(_):
            self.busy(False)
            self.password.clear()
            w.show_browser()

        def failed(e):
            self.busy(False)
            if isinstance(e, HostKeyChanged):
                w.stop_retrying()
                box = QMessageBox(QMessageBox.Warning, "The headset's identity changed",
                                  "This isn't the same identity as last time. That's normal after a factory "
                                  "reset or a different headset. Otherwise, another device may be posing as it.\n\n"
                                  f"New identity:\n{e.fingerprint}", parent=w)
                yes = box.addButton("Trust new identity", QMessageBox.AcceptRole)
                box.setDefaultButton(box.addButton(QMessageBox.Cancel))
                box.exec()
                if box.clickedButton() is yes:
                    self.attempt(True)
                return
            if quiet and not isinstance(e, NeedPassword):
                return
            self.say(explain(e))
            if isinstance(e, NeedPassword):
                w.stop_retrying()
                self.password.setFocus()

        w.bridge.run(lambda: w.frame.connect(host, port, user, password, remember, trust), ok, failed)

    def busy(self, on, text=""):
        self.button.setDisabled(on)
        self.button.setText(text if on else "Connect")

    def search(self):
        self.find.setDisabled(True)
        self.find.setText("Looking…")

        def reset():
            self.find.setDisabled(False)
            self.find.setText("Find headsets")

        def ok(found):
            reset()
            if not found:
                return self.say("No headsets found. Check yours is awake with Developer Mode on, or enter its IP "
                                "address from Steam Settings › Internet.")
            self.say("")
            if len(found) == 1:
                self.host.setText(found[0][1])
                return
            menu = QMenu(self)
            for name, ip in found:
                menu.addAction(f"{name}  ({ip})", lambda ip=ip: self.host.setText(ip))
            menu.exec(self.find.mapToGlobal(self.find.rect().bottomLeft()))

        self.window_.bridge.run(discover, ok, lambda e: (reset(), self.say(explain(e))))


class BrowserPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_, self.frame, self.bridge = window, window.frame, window.bridge
        self.path = "/"
        self.ticket = 0
        self.show_hidden = False
        self.entries, self.rows, self.headset = [], {}, ""
        self.settings = window.settings
        style = self.style()
        self.folder_icon = style.standardIcon(QStyle.SP_DirIcon)
        self.file_icon = style.standardIcon(QStyle.SP_FileIcon)
        self.big_folder, self.big_file = (framed(i.pixmap(48, 48)) for i in (self.folder_icon, self.file_icon))

        self.places = QListWidget()
        self.places.setFixedWidth(190)
        self.places.setIconSize(QSize(18, 18))
        self.places.setAccessibleName("Places")
        self.places.itemClicked.connect(lambda i: self.go(i.data(Qt.UserRole)))
        self.places.setContextMenuPolicy(Qt.CustomContextMenu)
        self.places.customContextMenuRequested.connect(self.places_menu)

        self.up = QPushButton("Up")
        self.up.clicked.connect(lambda: self.go(posixpath.dirname(self.path)))
        self.address = QLineEdit()
        self.address.setAccessibleName("Folder path")
        self.address.returnPressed.connect(lambda: self.go(self.address.text().strip() or "/"))
        self.search = QLineEdit(placeholderText="Search this folder", clearButtonEnabled=True)
        self.search.setAccessibleName("Search this folder")
        self.search.setFixedWidth(190)
        self.search.textChanged.connect(lambda _: self.fill())
        bar = QHBoxLayout()
        for w in (self.up, self.address, self.search):
            bar.addWidget(w, 1 if w is self.address else 0)

        send = QPushButton("Send files…", clicked=self.pick_files)
        self.save = QPushButton("Save to PC…", clicked=self.save_selected)
        self.shots = QPushButton("Get new screenshots", clicked=self.get_captures)
        self.shots.setToolTip("Copies the screenshots and recordings you haven't copied before")
        new = QPushButton("New folder", clicked=self.new_folder)
        self.options = QPushButton("Options")
        self.options.setMenu(QMenu(self))
        self.options.menu().aboutToShow.connect(self.fill_options)
        tools = QHBoxLayout()
        for w in (send, self.save, self.shots, new):
            tools.addWidget(w)
        tools.addStretch(1)
        tools.addWidget(self.options)

        self.model = QStandardItemModel(0, 3)
        self.view = FileView(self.frame)
        self.view.setModel(self.model)
        self.view.doubleClicked.connect(self.open_)
        self.view.dropped.connect(self.upload)
        self.view.drag_error.connect(lambda m: self.window_.problem("Some files weren't copied", m))
        self.view.customContextMenuRequested.connect(self.menu)
        self.view.selectionModel().selectionChanged.connect(lambda *a: self.save.setEnabled(bool(self.view.selected())))
        self.view.verticalScrollBar().valueChanged.connect(lambda _: self.look.start())
        self.hint = QLabel(HINT, objectName="hint", alignment=Qt.AlignCenter)
        self.previews = Previews(self.frame, self)
        self.previews.ready.connect(self.show_preview)
        self.look = QTimer(self, interval=80, singleShot=True)
        self.look.timeout.connect(self.ask_previews)
        self.transfers = Transfers(self.frame, self.bridge, explain)
        self.transfers.hide()
        self.transfers.changed.connect(self.show_status)
        self.transfers.finished.connect(self.transfer_ended)

        self.status = QLabel()
        self.progress = QProgressBar(maximum=1000, textVisible=False)
        self.progress.setFixedHeight(8)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self.transfers.cancel_current)
        self.space = QLabel(objectName="hint")
        self.list_button = QPushButton("Transfers", checkable=True)
        self.list_button.toggled.connect(self.transfers.setVisible)
        disconnect = QPushButton("Disconnect")
        disconnect.clicked.connect(self.disconnect_)
        foot = QHBoxLayout()
        foot.addWidget(self.status, 2)
        foot.addWidget(self.progress, 2)
        foot.addWidget(self.cancel)
        foot.addWidget(self.space)
        foot.addWidget(self.list_button)
        foot.addWidget(disconnect)

        right = QVBoxLayout()
        right.addLayout(bar)
        right.addLayout(tools)
        right.addWidget(self.view, 1)
        right.addWidget(self.hint)
        middle = QHBoxLayout()
        middle.addWidget(self.places)
        middle.addLayout(right, 1)
        outer = QVBoxLayout(self)
        outer.addLayout(middle, 1)
        outer.addWidget(self.transfers)
        outer.addLayout(foot)

        for keys, fn in ((QKeySequence.Refresh, self.refresh), (QKeySequence.Delete, self.delete), ("F2", self.rename),
                         ("Backspace", self.up.click), ("Return", lambda: self.open_(self.view.currentIndex()))):
            QShortcut(QKeySequence(keys), self.view, fn, context=Qt.WidgetShortcut)
        for keys, fn in ((QKeySequence.Paste, self.paste), (QKeySequence.Find, self.search.setFocus)):
            QShortcut(QKeySequence(keys), self, fn, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Esc"), self.search, self.search.clear, context=Qt.WidgetShortcut)
        self.show_status()

    # ---- browsing ----
    def start(self):
        """Called on every connection. After a reconnect, stay where we were."""
        same = self.headset == self.frame.fingerprint
        self.headset = self.frame.fingerprint
        self.go(self.path if same else self.frame.home, fallback=self.frame.home)
        self.found_places = []
        self.show_places()

        def ok(places):
            self.found_places = places
            self.show_places()
        self.bridge.run(self.frame.places, ok, self.window_.failed)
        self.transfers.headset_changed()
        self.transfers.next()

    def go(self, path, fallback=None):
        self.ticket += 1
        ticket = self.ticket

        def work():
            nonlocal path
            try:
                return self.frame.listdir(path), self.frame.free_space(path)
            except (FileNotFoundError, PermissionError):
                if not fallback or fallback == path:
                    raise
                path = fallback
                return self.frame.listdir(path), self.frame.free_space(path)

        def ok(result):
            if ticket != self.ticket:
                return  # the user has already moved on
            self.entries, free = result
            new = posixpath.normpath(path)
            if new != self.path:
                self.path = new
                self.search.blockSignals(True)  # fill() runs just below
                self.search.clear()
                self.search.blockSignals(False)
            self.address.setText(self.path)
            self.up.setEnabled(self.path != "/")
            self.space.setText(f"{human(free)} free" if free is not None else "")
            self.fill()

        def failed(e):
            if ticket == self.ticket:
                self.address.setText(self.path)
                self.window_.failed(e)
        self.bridge.run(work, ok, failed)

    # ---- sidebar ----
    def pins(self):
        return self.settings.data["pins"].setdefault(self.headset, [])

    def show_places(self):
        self.places.clear()
        rows = [(label, path, False) for label, path in self.found_places]
        rows += [("★ " + (posixpath.basename(path) or "/"), path, True) for path in self.pins()]
        for label, path, pinned in rows:
            item = QListWidgetItem(self.folder_icon, label)
            item.setData(Qt.UserRole, path)
            item.setData(Qt.UserRole + 1, pinned)
            item.setToolTip(path)
            self.places.addItem(item)

    def places_menu(self, pos):
        item = self.places.itemAt(pos)
        if item and item.data(Qt.UserRole + 1):
            menu = QMenu(self)
            menu.addAction("Unpin", lambda: self.toggle_pin(item.data(Qt.UserRole)))
            menu.exec(self.places.viewport().mapToGlobal(pos))

    def toggle_pin(self, path):
        pins = self.pins()
        pins.remove(path) if path in pins else pins.append(path)
        self.settings.save()
        self.show_places()

    def refresh(self):
        self.go(self.path)

    def fill(self):
        wanted = self.search.text().strip().lower()
        shown = [e for e in self.entries if (self.show_hidden or not e.name.startswith(".")) and wanted in e.name.lower()]
        pictures = self.settings.data["previews"] and any(previewable(e) for e in shown)
        self.view.setIconSize(SIZE if pictures else QSize(18, 18))
        self.view.setStyleSheet("QTreeView::item { height: 68px; }" if pictures else "")
        folder_icon, file_icon = ((self.big_folder, self.big_file) if pictures
                                  else (self.folder_icon, self.file_icon))
        self.model.clear()
        self.rows = {}
        self.model.setHorizontalHeaderLabels(["Name", "Size", "Modified"])
        for e in shown:
            name = QStandardItem(folder_icon if e.is_dir else file_icon, e.name)
            name.setData(e, Qt.UserRole)
            self.rows[e.path] = name
            if pictures and (image := self.previews.get(e)):
                name.setIcon(framed(QPixmap.fromImage(image)))
            size = QStandardItem("" if e.is_dir else human(e.size))
            size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            when = QStandardItem(datetime.datetime.fromtimestamp(e.mtime).strftime("%d %b %Y  %H:%M"))
            self.model.appendRow([name, size, when])
        header = self.view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        self.view.setColumnWidth(1, 100)
        self.view.setColumnWidth(2, 160)
        self.save.setEnabled(False)
        self.hint.setText(f"Nothing here matches “{self.search.text().strip()}”." if wanted and not shown else HINT)
        self.look.start()

    # ---- previews: only for rows on screen ----
    def ask_previews(self):
        if not self.settings.data["previews"] or not self.frame.connected:
            return self.previews.want([])
        area, wanted = self.view.viewport().rect(), []
        first = self.view.indexAt(area.topLeft())
        for row in range(max(first.row(), 0), self.model.rowCount()):
            if self.view.visualRect(self.model.index(row, 0)).top() > area.bottom():
                break
            entry = self.view.entry(self.model.index(row, 0))
            if previewable(entry):
                wanted.append(entry)
        self.previews.want(wanted)

    def show_preview(self, entry, image):
        item = self.rows.get(entry.path)
        if item and self.settings.data["previews"] and item.data(Qt.UserRole).mtime == entry.mtime:
            item.setIcon(framed(QPixmap.fromImage(image)))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.look.start()

    def open_(self, index):
        entry = self.view.entry(index)
        if entry and entry.is_dir:
            self.go(entry.path)

    def menu(self, pos):
        chosen = self.view.selected()
        menu = QMenu(self)
        if chosen:
            menu.addAction("Save to PC…", self.save_selected)
            if len(chosen) == 1:
                menu.addAction("Rename…", self.rename)
            menu.addAction("Delete…", self.delete)
            menu.addSeparator()
        folder = chosen[0].path if len(chosen) == 1 and chosen[0].is_dir else None if chosen else self.path
        if folder:
            menu.addAction("Unpin from sidebar" if folder in self.pins() else "Pin to sidebar",
                           lambda: self.toggle_pin(folder))
            included = menu.addAction("Include in “Get new screenshots”", lambda: self.toggle_captures(folder))
            included.setCheckable(True)
            included.setChecked(folder in self.capture_folders())
            menu.addSeparator()
        menu.addAction("Paste", self.paste).setEnabled(self.can_paste())
        menu.addAction("New folder…", self.new_folder)
        menu.addAction("Refresh", self.refresh)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def fill_options(self):
        menu, data = self.options.menu(), self.settings.data
        menu.clear()

        def switch(text, on, fn, enabled=True):
            action = menu.addAction(text, fn)
            action.setCheckable(True)
            action.setChecked(on)
            action.setEnabled(enabled)
        switch("Show image previews", data["previews"], self.toggle_previews)
        switch("Show hidden files", self.show_hidden, self.toggle_hidden)
        menu.addSeparator()
        menu.addAction("Open screenshots folder on this PC", self.open_captures)
        menu.addAction("Change screenshots folder…", self.pick_captures)
        menu.addSeparator()
        switch("Add to Explorer's “Send to” menu", extras.in_send_to(), self.toggle_send_to,
               bool(extras.program()))
        switch("Tell me about new versions (asks GitHub)", data["updates"], self.toggle_updates)

    def toggle_hidden(self):
        self.show_hidden = not self.show_hidden
        self.refresh()

    def toggle_previews(self):
        self.settings.data["previews"] = not self.settings.data["previews"]
        self.settings.save()
        self.fill()

    def toggle_updates(self):
        self.settings.data["updates"] = not self.settings.data["updates"]
        self.settings.save()
        self.window_.check_updates()

    def toggle_send_to(self):
        try:
            extras.set_send_to(not extras.in_send_to())
        except OSError as e:
            self.window_.problem("Send to menu", explain(e))

    def _change(self, work):
        self.bridge.run(work, lambda _: self.refresh(), lambda e: (self.refresh(), self.window_.failed(e)))

    def _ask_name(self, title, text=""):
        name, ok = QInputDialog.getText(self, title, "Name:", text=text)
        name = name.strip()
        if not ok or not name or name == text:
            return None
        if "/" in name or name in (".", ".."):
            self.window_.problem(title, "Names can't contain “/”.")
            return None
        return name

    def new_folder(self):
        if name := self._ask_name("New folder"):
            path = posixpath.join(self.path, name)
            self._change(lambda: self.frame.mkdir(path))

    def rename(self):
        chosen = self.view.selected()
        if len(chosen) == 1 and (name := self._ask_name("Rename", chosen[0].name)):
            old = chosen[0].path
            self._change(lambda: self.frame.rename(old, posixpath.join(posixpath.dirname(old), name)))

    def delete(self):
        chosen = self.view.selected()
        if not chosen:
            return
        what = f"“{chosen[0].name}”" if len(chosen) == 1 else f"{len(chosen)} items"
        box = QMessageBox(QMessageBox.Warning, "Delete from headset",
                          f"Delete {what} from the headset? This can't be undone.", parent=self)
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        if box.clickedButton() is yes:
            self._change(lambda: [self.frame.delete(e) for e in chosen])

    # ---- transfers ----
    def pick_files(self):
        if paths := QFileDialog.getOpenFileNames(self, "Send files to the headset")[0]:
            self.upload(paths, None)

    def upload(self, paths, folder):
        if paths:
            self.transfers.add("up", paths, folder.path if folder else self.path)

    def save_selected(self):
        if chosen := self.view.selected():
            if dest := QFileDialog.getExistingDirectory(self, "Save to"):
                self.transfers.add("down", chosen, dest)

    def can_paste(self):
        mime = QGuiApplication.clipboard().mimeData()
        return bool(mime) and (any(u.isLocalFile() for u in mime.urls()) or mime.hasImage())

    def paste(self):
        """Send copied files, or a copied picture such as a screenshot, to this folder."""
        mime = QGuiApplication.clipboard().mimeData()
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()] if mime else []
        if paths:
            return self.upload(paths, None)
        image = QGuiApplication.clipboard().image()
        if image.isNull():
            return
        temp = tempfile.mkdtemp(prefix="FrameShuttle-")
        name = datetime.datetime.now().strftime("Pasted %Y-%m-%d %H.%M.%S.png")
        if image.save(str(Path(temp, name))):
            self.transfers.add("up", [str(Path(temp, name))], self.path, temp=temp)
        else:
            self.window_.problem("Paste", "That picture couldn't be read from the clipboard.")

    def show_status(self):
        transfers = self.transfers
        job, waiting = transfers.job, len(transfers.unfinished()) - bool(transfers.job)
        for w in (self.progress, self.cancel):
            w.setVisible(bool(job))
        self.list_button.setText(f"Transfers ({len(transfers.jobs)})" if transfers.jobs else "Transfers")
        self.shots.setEnabled(not any(j.kind == "captures" for j in transfers.unfinished()))
        metrics = self.status.fontMetrics()
        if not job:
            self.status.setText(metrics.elidedText(transfers.message, Qt.ElideRight, 420))
            self.status.setToolTip(transfers.message)
            return
        verb = "Sending" if job.direction == "up" else "Saving"
        more = f"  (+{waiting} waiting)" if waiting else ""
        name = metrics.elidedText(job.current, Qt.ElideMiddle, 200)
        self.status.setText(f"{verb} {name}  {human(job.done)} of {human(job.total)}{more}"
                            if job.total else f"Preparing…{more}")
        self.progress.setValue(int(1000 * job.done / job.total) if job.total else 0)

    def transfer_ended(self, job):
        if job.direction == "up" and self.frame.connected:
            self.refresh()
        if job.state == FAILED:
            self.list_button.setChecked(True)
        self.window_.check()

    # ---- screenshots ----
    def capture_folders(self):
        return self.settings.data["capture_folders"].setdefault(self.headset, [])

    def toggle_captures(self, folder):
        folders = self.capture_folders()
        folders.remove(folder) if folder in folders else folders.append(folder)
        self.settings.save()

    def captures_dir(self):
        pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        return Path(self.settings.data["captures_dir"] or Path(pictures, "Steam Frame"))

    def pick_captures(self):
        if folder := QFileDialog.getExistingDirectory(self, "Save screenshots to", str(self.captures_dir())):
            self.settings.data["captures_dir"] = folder
            self.settings.save()

    def open_captures(self):
        try:
            self.captures_dir().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return self.window_.problem("Screenshots folder", str(e))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.captures_dir())))

    def get_captures(self):
        dest, seen, extra = self.captures_dir(), Seen(self.headset), list(self.capture_folders())
        self.shots.setEnabled(False)
        self.say("Looking for new screenshots…")

        def work():
            dest.mkdir(parents=True, exist_ok=True)
            here = {p.name.lower(): p.stat().st_size for p in dest.iterdir() if p.is_file()}
            new = []
            for e in self.frame.captures(extra):
                if seen.key(e) in seen.keys:
                    continue
                if here.get(windows_name(e.name).lower()) == e.size:
                    seen.add(e)  # copied some other way
                else:
                    new.append(e)
            seen.save()
            return sorted(new, key=lambda e: e.mtime)

        def copied(entry):
            seen.add(entry)
            seen.save()

        def ok(new):
            self.say("" if new else "No new screenshots or recordings")
            if new:
                count = "1 new screenshot" if len(new) == 1 else f"{len(new)} new screenshots"
                self.transfers.add("down", new, str(dest), label=count, on_conflict=lambda names: "both",
                                   on_file=copied, kind="captures")

        def failed(e):
            self.say("")
            self.window_.failed(e)
        self.bridge.run(work, ok, failed)

    def say(self, text):
        self.transfers.message = text
        self.show_status()

    def disconnect_(self):
        if self.window_.may_stop():
            self.window_.shut()
            self.window_.show_connect("")


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Frame Shuttle {__version__}")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.png"))))
        self.setStyleSheet(STYLE)
        self.resize(980, 640)
        self.settings = Settings()
        self.frame = Frame(self.settings)
        self.bridge = Bridge()
        self.connect_page, self.browser = ConnectPage(self), BrowserPage(self)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.connect_page)
        self.stack.addWidget(self.browser)
        self.notice = QFrame(objectName="notice")
        self.notice_text = QLabel()
        later = QPushButton("Not now", clicked=self.notice.hide)
        get = QPushButton("Open download page", clicked=lambda: QDesktopServices.openUrl(QUrl(extras.RELEASES)))
        row = QHBoxLayout(self.notice)
        row.addWidget(self.notice_text, 1)
        row.addWidget(get)
        row.addWidget(later)
        self.notice.hide()
        middle = QWidget()
        box = QVBoxLayout(middle)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.notice)
        box.addWidget(self.stack, 1)
        self.setCentralWidget(middle)
        self.pending = []  # files sent from Explorer before we were connected
        self.retrying = False
        again = QTimer(self, interval=5000)
        again.timeout.connect(self.retry)
        again.start()
        try:
            extras.repair_send_to()
        except OSError:
            pass
        self.check_updates()
        watch = QTimer(self, interval=2000)
        watch.timeout.connect(self.check)
        watch.start()
        if self.remembered():
            self.connect_page.submit()

    def remembered(self):
        d = self.settings.data
        return f"{d['user']}@{d['host']}:{d['port']}" in d["keyed"]

    def show_browser(self):
        self.retrying = False
        self.browser.say("")
        self.stack.setCurrentWidget(self.browser)
        self.browser.start()
        self.send_pending()

    def show_connect(self, message):
        self.stack.setCurrentWidget(self.connect_page)
        self.connect_page.say(message)

    def check(self):
        if self.stack.currentWidget() is not self.browser or self.frame.connected:
            return
        text = "The headset disconnected. It may have gone to sleep. "
        self.retrying = self.remembered()
        text += ("Wake it up and Frame Shuttle will reconnect by itself." if self.retrying
                 else "Wake it up, then connect again.")
        if self.browser.transfers.unfinished():
            text += " Your transfers will carry on where they stopped."
        self.show_connect(text)

    def retry(self):
        if self.retrying and self.stack.currentWidget() is self.connect_page and self.connect_page.button.isEnabled():
            self.connect_page.attempt(False, quiet=True)

    def stop_retrying(self):
        self.retrying = False

    # ---- files from Explorer's "Send to" ----
    def receive(self, paths):
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.pending += paths
        self.send_pending()

    def send_pending(self):
        if not self.pending:
            return
        if self.stack.currentWidget() is not self.browser or not self.frame.connected:
            count = "1 item" if len(self.pending) == 1 else f"{len(self.pending)} items"
            return self.connect_page.say(f"{count} will be sent to the headset once it's connected.")
        paths, self.pending = self.pending, []

        def failed(e):
            self.pending = paths + self.pending
            self.failed(e)
        self.bridge.run(self.frame.inbox, lambda folder: self.browser.transfers.add("up", paths, folder), failed)

    def check_updates(self):
        if not self.settings.data["updates"]:
            return self.notice.hide()

        def ok(version):
            if version and self.settings.data["updates"]:
                self.notice_text.setText(f"Frame Shuttle {version} is available.")
                self.notice.show()
        self.bridge.run(extras.newer_version, ok, lambda e: None)

    def failed(self, e):
        if self.stack.currentWidget() is self.browser and self.frame.connected:
            self.problem("That didn't work", explain(e))
        else:
            self.check()

    def problem(self, title, text):
        QMessageBox.warning(self, title, text)

    def may_stop(self):
        if not self.browser.transfers.unfinished() and not dragout._alive:
            return True
        return QMessageBox.question(self, "Files are still copying", "Stop copying?") == QMessageBox.Yes

    def shut(self):
        """Stop transfers, giving the current one a moment to clean up, then disconnect."""
        self.retrying = False
        transfers = self.browser.transfers
        transfers.stop()
        for _ in range(2):  # closing the connection frees a transfer that is stuck on a dead link
            end = time.monotonic() + 3
            while transfers.job and time.monotonic() < end:
                QApplication.processEvents(QEventLoop.ExcludeUserInputEvents, 50)
                time.sleep(0.01)
            self.frame.close()

    def closeEvent(self, e):
        if self.may_stop():
            self.shut()
            self.browser.transfers.tidy_all()
            e.accept()
        else:
            e.ignore()
