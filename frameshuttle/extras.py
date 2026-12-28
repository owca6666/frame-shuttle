"""Optional Windows touches: Explorer's "Send to" menu, one shared window, and the update notice."""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import QFile, QFileInfo, QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from . import __version__
from .engine import config_dir

RELEASES = "https://github.com/owca6666/frame-shuttle/releases/latest"
RELEASES_API = "https://api.github.com/repos/owca6666/frame-shuttle/releases/latest"


# ---- Explorer: right-click › Send to › Steam Frame ----
def program():
    """The .exe to put in the menu, or None when running from source."""
    return sys.executable if getattr(sys, "frozen", False) else None


def _shortcut():
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/SendTo/Steam Frame.lnk"


def in_send_to():
    return _shortcut().exists()


def set_send_to(on):
    link = _shortcut()
    link.unlink(missing_ok=True)
    if on and not QFile.link(program(), str(link)):
        raise OSError("Windows didn't allow the shortcut to be created.")


def repair_send_to():
    """Follow the program if it was moved since the shortcut was made."""
    if program() and in_send_to():
        target = QFileInfo(str(_shortcut())).symLinkTarget()
        if not target or os.path.normcase(os.path.abspath(target)) != os.path.normcase(program()):
            set_send_to(True)


# ---- one window: later launches hand their files to the first ----
def _channel():
    return "FrameShuttle-" + hashlib.sha256(str(config_dir()).lower().encode()).hexdigest()[:16]


def hand_over(paths):
    """Give `paths` to a Frame Shuttle that is already open. False if there isn't one."""
    socket = QLocalSocket()
    socket.connectToServer(_channel())
    if not socket.waitForConnected(1000):
        return False
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # let the open window come to the front
    socket.write(json.dumps(paths).encode() + b"\n")
    socket.waitForBytesWritten(3000)
    # The other side closes once it has read everything.
    return socket.state() == QLocalSocket.UnconnectedState or socket.waitForDisconnected(5000)


def claim(paths):
    """Decide whether this launch opens the window. Returns a lock to keep, or None if handed over.

    The lock settles launches that start together, before either is ready to listen.
    """
    lock = QLockFile(str(config_dir() / "open.lock"))
    lock.setStaleLockTime(0)  # only stale if its program is gone
    for _ in range(60):
        if hand_over(paths):
            return None
        if lock.tryLock(0):
            break
        time.sleep(0.25)
    return lock


def listen(parent, receive):
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.UserAccessOption)  # this Windows user only

    def connected():
        while socket := server.nextPendingConnection():
            def read(socket=socket):
                if socket.canReadLine():
                    line = bytes(socket.readLine())
                    socket.disconnectFromServer()
                    try:
                        paths = [p for p in json.loads(line) if isinstance(p, str)]
                    except (ValueError, TypeError):
                        return
                    receive(paths)
            socket.readyRead.connect(read)
            socket.disconnected.connect(socket.deleteLater)
            read()
    server.newConnection.connect(connected)
    server.listen(_channel())
    return server


# ---- update notice ----
def _numbers(version):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version)
    return tuple(map(int, match.groups())) if match else None


def newer_version(url=RELEASES_API):
    """The latest version if it's newer than this one, else None. Sends nothing about the user."""
    request = urllib.request.Request(url, headers={"User-Agent": "FrameShuttle"})
    with urllib.request.urlopen(request, timeout=10) as reply:
        latest = str(json.loads(reply.read(1_000_000)).get("tag_name", ""))
    found = _numbers(latest)
    return latest.lstrip("v") if found and found > _numbers(__version__) else None
