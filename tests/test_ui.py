import os
import time

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from fake_frame import PASSWORD, FakeFrame
from frameshuttle.ui import Window


def wait(cond, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def shot(w, name):
    if folder := os.environ.get("SHOTS"):
        w.grab().save(f"{folder}/{name}.png")


def names(w):
    return [w.browser.model.item(r).text() for r in range(w.browser.model.rowCount())]


def drop(view, paths, pos):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    args = (Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
    enter = QDragEnterEvent(pos.toPoint(), *args)
    view.dragEnterEvent(enter)
    event = QDropEvent(pos, *args)
    view.dropEvent(event)
    assert enter.isAccepted() and event.dropAction() == Qt.CopyAction


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAMESHUTTLE_CONFIG", str(tmp_path / "cfg"))
    app = QApplication.instance() or QApplication([])
    fake = FakeFrame(tmp_path / "headset")
    (fake.home / "Videos/clip.mp4").write_bytes(b"v" * 4_200_000)
    (fake.home / "notes.txt").write_text("hello")
    w = Window()
    w.fake = fake
    w.problems = []
    w.problem = lambda *a: w.problems.append(a)
    w.show()
    page = w.connect_page
    page.host.setText("127.0.0.1")
    page.port.setValue(fake.port)
    yield w
    w.browser.stop()
    w.frame.close()
    w.close()
    fake.close()
    app.processEvents()


def sign_in(w):
    w.connect_page.password.setText(PASSWORD)
    w.connect_page.button.click()
    wait(lambda: "notes.txt" in names(w) and w.browser.places.count() > 4)


def test_connect_drop_and_disconnect(window, tmp_path):
    w, page = window, window.connect_page
    shot(w, "1-connect")
    page.password.setText("nope")
    page.button.click()
    wait(lambda: page.message.isVisible())
    assert "did not accept" in page.message.text()
    sign_in(w)
    shot(w, "2-browser")
    assert ".ssh" not in names(w)
    w.browser.toggle_hidden()
    wait(lambda: ".ssh" in names(w))

    view = w.browser.view
    (tmp_path / "song.mp3").write_bytes(b"s" * 9_000_000)
    drop(view, [tmp_path / "song.mp3"], QPointF(200, view.viewport().height() - 5))
    wait(lambda: "song.mp3" in names(w))
    assert (w.fake.home / "song.mp3").stat().st_size == 9_000_000
    row = names(w).index("Videos")  # dropping on a folder row sends into that folder
    drop(view, [tmp_path / "song.mp3"], QPointF(view.visualRect(w.browser.model.index(row, 0)).center()))
    wait(lambda: (w.fake.home / "Videos/song.mp3").exists() and not w.browser.job)
    shot(w, "3-sent")

    w.fake.drop_connections()
    wait(lambda: w.stack.currentWidget() is page)
    assert "asleep" in page.message.text() or "sleep" in page.message.text()
    page.button.click()  # remembered: no password needed
    wait(lambda: w.stack.currentWidget() is w.browser)
    assert not w.problems


def test_save_and_errors(window, tmp_path):
    w = window
    sign_in(w)
    out = tmp_path / "out"
    out.mkdir()
    entry = w.browser.view.entry(w.browser.model.index(names(w).index("Videos"), 0))
    w.browser.enqueue("down", [entry], out)
    wait(lambda: not w.browser.job)
    assert (out / "Videos/clip.mp4").stat().st_size == 4_200_000
    assert w.browser.status.text() == "Saved 1 file to this PC"
    w.browser.go("/nowhere")
    wait(lambda: w.problems)
    assert w.browser.path == "/home/steamos"
