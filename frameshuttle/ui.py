"""The window: a connect page, and a browser for the headset you drag files in and out of."""
import datetime
import posixpath
import queue
import socket
import threading
from pathlib import Path

import paramiko
from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar,
    QPushButton, QSpinBox, QStackedWidget, QStyle, QTreeView, QVBoxLayout, QWidget)

from . import __version__, dragout
from .engine import Cancelled, Frame, HostKeyChanged, Job, NeedPassword, Settings, discover, human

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

    def attempt(self, trust):
        w = self.window_
        host, user = self.host.text().strip(), self.user.text().strip()
        if not host or not user:
            return self.say("Enter the headset's name or IP address, and the username.")
        port, password, remember = self.port.value(), self.password.text(), self.remember.isChecked()
        self.say("")
        self.busy(True)

        def ok(_):
            self.busy(False)
            self.password.clear()
            w.show_browser()

        def failed(e):
            self.busy(False)
            if isinstance(e, HostKeyChanged):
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
            self.say(explain(e))
            if isinstance(e, NeedPassword):
                self.password.setFocus()

        w.bridge.run(lambda: w.frame.connect(host, port, user, password, remember, trust), ok, failed)

    def busy(self, on):
        self.button.setDisabled(on)
        self.button.setText("Connecting…" if on else "Connect")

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
        self.jobs, self.job, self.finished = [], None, ""
        style = self.style()
        self.folder_icon = style.standardIcon(QStyle.SP_DirIcon)
        self.file_icon = style.standardIcon(QStyle.SP_FileIcon)

        self.places = QListWidget()
        self.places.setFixedWidth(190)
        self.places.setIconSize(QSize(18, 18))
        self.places.setAccessibleName("Places")
        self.places.itemClicked.connect(lambda i: self.go(i.data(Qt.UserRole)))

        self.up = QPushButton("Up")
        self.up.clicked.connect(lambda: self.go(posixpath.dirname(self.path)))
        self.address = QLineEdit()
        self.address.setAccessibleName("Folder path")
        self.address.returnPressed.connect(lambda: self.go(self.address.text().strip() or "/"))
        new = QPushButton("New folder")
        new.clicked.connect(self.new_folder)
        send = QPushButton("Send files…")
        send.clicked.connect(self.pick_files)
        self.save = QPushButton("Save to PC…")
        self.save.clicked.connect(self.save_selected)
        bar = QHBoxLayout()
        for w in (self.up, self.address, new, send, self.save):
            bar.addWidget(w, 1 if w is self.address else 0)

        self.model = QStandardItemModel(0, 3)
        self.view = FileView(self.frame)
        self.view.setModel(self.model)
        self.view.doubleClicked.connect(self.open_)
        self.view.dropped.connect(self.upload)
        self.view.drag_error.connect(lambda m: self.window_.problem("Some files weren't copied", m))
        self.view.customContextMenuRequested.connect(self.menu)
        self.view.selectionModel().selectionChanged.connect(lambda *a: self.save.setEnabled(bool(self.view.selected())))
        self.hint = QLabel("Drop files here to send them to the headset. Drag files out to copy them to this PC.",
                           objectName="hint", alignment=Qt.AlignCenter)

        self.status = QLabel()
        self.progress = QProgressBar(maximum=1000, textVisible=False)
        self.progress.setFixedHeight(8)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self.stop)
        self.space = QLabel(objectName="hint")
        disconnect = QPushButton("Disconnect")
        disconnect.clicked.connect(self.disconnect_)
        foot = QHBoxLayout()
        foot.addWidget(self.status, 2)
        foot.addWidget(self.progress, 2)
        foot.addWidget(self.cancel)
        foot.addWidget(self.space)
        foot.addWidget(disconnect)

        right = QVBoxLayout()
        right.addLayout(bar)
        right.addWidget(self.view, 1)
        right.addWidget(self.hint)
        middle = QHBoxLayout()
        middle.addWidget(self.places)
        middle.addLayout(right, 1)
        outer = QVBoxLayout(self)
        outer.addLayout(middle, 1)
        outer.addLayout(foot)

        for keys, fn in ((QKeySequence.Refresh, self.refresh), (QKeySequence.Delete, self.delete), ("F2", self.rename),
                         ("Backspace", self.up.click), ("Return", lambda: self.open_(self.view.currentIndex()))):
            QShortcut(QKeySequence(keys), self.view, fn, context=Qt.WidgetShortcut)
        self.idle()

    # ---- browsing ----
    def start(self):
        self.go(self.frame.home)

        def ok(places):
            self.places.clear()
            for label, path in places:
                item = QListWidgetItem(self.folder_icon, label)
                item.setData(Qt.UserRole, path)
                item.setToolTip(path)
                self.places.addItem(item)
        self.bridge.run(self.frame.places, ok, self.window_.failed)

    def go(self, path):
        self.ticket += 1
        ticket = self.ticket

        def work():
            return self.frame.listdir(path), self.frame.free_space(path)

        def ok(result):
            if ticket != self.ticket:
                return  # the user has already moved on
            entries, free = result
            self.path = posixpath.normpath(path)
            self.address.setText(self.path)
            self.up.setEnabled(self.path != "/")
            self.space.setText(f"{human(free)} free" if free is not None else "")
            self.fill(entries)

        def failed(e):
            if ticket == self.ticket:
                self.address.setText(self.path)
                self.window_.failed(e)
        self.bridge.run(work, ok, failed)

    def refresh(self):
        self.go(self.path)

    def fill(self, entries):
        self.model.clear()
        self.model.setHorizontalHeaderLabels(["Name", "Size", "Modified"])
        for e in entries:
            if e.name.startswith(".") and not self.show_hidden:
                continue
            name = QStandardItem(self.folder_icon if e.is_dir else self.file_icon, e.name)
            name.setData(e, Qt.UserRole)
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
        menu.addAction("New folder…", self.new_folder)
        menu.addAction("Refresh", self.refresh)
        hidden = menu.addAction("Show hidden files", self.toggle_hidden)
        hidden.setCheckable(True)
        hidden.setChecked(self.show_hidden)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def toggle_hidden(self):
        self.show_hidden = not self.show_hidden
        self.refresh()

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

    # ---- transfers, one at a time ----
    def pick_files(self):
        if paths := QFileDialog.getOpenFileNames(self, "Send files to the headset")[0]:
            self.upload(paths, None)

    def upload(self, paths, folder):
        self.enqueue("up", paths, folder.path if folder else self.path)

    def save_selected(self):
        if chosen := self.view.selected():
            if dest := QFileDialog.getExistingDirectory(self, "Save to"):
                self.enqueue("down", chosen, dest)

    def enqueue(self, direction, sources, dest):
        self.jobs.append(Job(self.frame, direction, sources, dest))
        self.next()

    def next(self):
        if self.job or not self.jobs:
            return
        job = self.job = self.jobs.pop(0)
        job.on_conflict = self.ask_conflict
        job.current = ""

        def progress(done, total, name):  # read by the timer, so fast transfers don't flood the UI
            job.current = name
        job.on_progress = progress
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        for w in (self.progress, self.cancel):
            w.show()
        self.tick()

        def end(message, error=None):
            self.timer.stop()
            self.job = None
            self.finished = message
            self.idle()
            if job.direction == "up" and self.frame.connected:
                self.refresh()
            if error:
                self.jobs.clear()
                self.window_.failed(error)
            self.next()

        def ok(_):
            count = "1 file" if job.files == 1 else f"{job.files} files"
            end(f"Sent {count} to the headset" if job.direction == "up" else f"Saved {count} to this PC")

        def failed(e):
            if isinstance(e, Cancelled):
                end("Cancelled")
            else:
                end("Transfer stopped", e)
        self.bridge.run(job.run, ok, failed)

    def tick(self):
        job = self.job
        if not job:
            return
        verb = "Sending" if job.direction == "up" else "Saving"
        waiting = f"  (+{len(self.jobs)} waiting)" if self.jobs else ""
        name = self.status.fontMetrics().elidedText(job.current, Qt.ElideMiddle, 200)
        self.status.setText(f"{verb} {name}  {human(job.done)} of {human(job.total)}{waiting}"
                            if job.total else f"Preparing…{waiting}")
        self.progress.setValue(int(1000 * job.done / job.total) if job.total else 0)

    def idle(self):
        self.progress.hide()
        self.cancel.hide()
        self.status.setText(self.finished)

    def stop(self):
        self.jobs.clear()
        if self.job:
            self.job.cancel.set()

    def ask_conflict(self, names):
        """Called on a worker thread; waits for the answer from the UI thread."""
        answer = queue.Queue()

        def ask():
            what = f"“{names[0]}” already exists" if len(names) == 1 else f"{len(names)} items already exist"
            box = QMessageBox(QMessageBox.Question, "Already there",
                              f"{what} in that folder. Folders that already exist are merged.", parent=self)
            replace = box.addButton("Replace", QMessageBox.DestructiveRole)
            both = box.addButton("Keep both", QMessageBox.AcceptRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(both)
            box.exec()
            answer.put({replace: "replace", both: "both"}.get(box.clickedButton(), "cancel"))
        self.bridge.call.emit(ask)
        return answer.get()

    def disconnect_(self):
        if self.window_.may_stop():
            self.stop()
            self.frame.close()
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
        self.setCentralWidget(self.stack)
        watch = QTimer(self, interval=2000)
        watch.timeout.connect(self.check)
        watch.start()
        d = self.settings.data
        if f"{d['user']}@{d['host']}:{d['port']}" in d["keyed"]:
            self.connect_page.submit()

    def show_browser(self):
        self.browser.finished = ""
        self.browser.idle()
        self.stack.setCurrentWidget(self.browser)
        self.browser.start()

    def show_connect(self, message):
        self.stack.setCurrentWidget(self.connect_page)
        self.connect_page.say(message)

    def check(self):
        if self.stack.currentWidget() is self.browser and not self.frame.connected:
            self.browser.stop()
            self.show_connect("The headset disconnected. It may have gone to sleep. Wake it up, then connect again.")

    def failed(self, e):
        if self.stack.currentWidget() is self.browser and self.frame.connected:
            self.problem("That didn't work", explain(e))
        else:
            self.check()

    def problem(self, title, text):
        QMessageBox.warning(self, title, text)

    def may_stop(self):
        if not self.browser.job and not dragout._alive:
            return True
        return QMessageBox.question(self, "Files are still copying", "Stop copying?") == QMessageBox.Yes

    def closeEvent(self, e):
        if self.may_stop():
            self.browser.stop()
            self.frame.close()
            e.accept()
        else:
            e.ignore()
