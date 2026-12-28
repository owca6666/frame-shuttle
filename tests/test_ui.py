import os
import subprocess
import sys
import threading
import time

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage
from PySide6.QtWidgets import QApplication

from fake_frame import PASSWORD, FakeFrame
from frameshuttle import engine, extras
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
    w.shut()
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
    wait(lambda: (w.fake.home / "Videos/song.mp3").exists() and not w.browser.transfers.job)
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
    w.browser.transfers.add("down", [entry], str(out))
    wait(lambda: not w.browser.transfers.job)
    assert (out / "Videos/clip.mp4").stat().st_size == 4_200_000
    assert w.browser.status.text() == "Saved 1 file to this PC"
    w.browser.go("/nowhere")
    wait(lambda: w.problems)
    assert w.browser.path == "/home/steamos"


def picture(path, colour="red", size=(1600, 900)):
    image = QImage(*size, QImage.Format_RGB32)
    image.fill(QColor(colour))
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path))


def go(w, path):
    w.browser.go(path)
    wait(lambda: w.browser.path == path)


def test_interrupted_transfer_carries_on_by_itself(window, tmp_path):
    w, t = window, window.browser.transfers
    sign_in(w)
    go(w, "/home/steamos/Videos")
    blob = os.urandom(60_000_000)
    (tmp_path / "film.mkv").write_bytes(blob)
    job = t.add("up", [str(tmp_path / "film.mkv")], "/home/steamos/Videos")
    wait(lambda: job.done > 10_000_000)
    w.fake.drop_connections()
    wait(lambda: w.stack.currentWidget() is w.connect_page)
    assert "carry on" in w.connect_page.message.text()
    wait(lambda: job.state == "done", 30)  # nobody presses anything
    assert (w.fake.home / "Videos/film.mkv").read_bytes() == blob
    assert w.stack.currentWidget() is w.browser and w.browser.path == "/home/steamos/Videos"
    assert not list(w.fake.root.rglob("*" + engine.PART)) and not w.problems


def test_transfer_list(window, tmp_path):
    w, t = window, window.browser.transfers
    sign_in(w)
    go(w, "/home/steamos/Documents")
    for n in "abcd":
        (tmp_path / n).write_bytes(n.encode() * 1000)
    held = t.next
    t.next = lambda: None  # hold the queue still while it's rearranged
    a, b, c, d = [t.add("up", [str(tmp_path / n)], "/home/steamos/Documents") for n in "abcd"]
    t.list.setCurrentRow(2)
    t.up.click()
    assert t.jobs == [a, c, b, d] and t.picked() is c
    t.list.setCurrentRow(3)
    t.drop.click()
    assert d.state == "cancelled"
    (tmp_path / "c").unlink()  # so this one fails
    w.browser.list_button.setChecked(True)
    shot(w, "4-transfers")
    t.next = held
    t.next()
    wait(lambda: not t.unfinished())
    assert [j.state for j in t.jobs] == ["done", "failed", "done", "cancelled"]
    (tmp_path / "c").write_bytes(b"back")
    t.list.setCurrentRow(1)
    t.again.click()
    wait(lambda: c.state == "done")
    assert (w.fake.home / "Documents/c").read_bytes() == b"back"
    assert not (w.fake.home / "Documents/d").exists()
    t.clear.click()
    assert t.jobs == [] and t.list.count() == 0


def test_queue_never_moves_to_another_headset(window, tmp_path):
    w, t = window, window.browser.transfers
    sign_in(w)
    (tmp_path / "x").write_bytes(b"x")
    held, t.next = t.next, lambda: None
    job = t.add("up", [str(tmp_path / "x")], "/home/steamos")
    t.next = held
    w.frame.fingerprint = "SHA256:someone-else"
    w.browser.start()
    assert job.state == "cancelled"
    t.list.setCurrentRow(0)
    assert not t.again.isEnabled()


def test_search_previews_and_pins(window):
    w, b = window, window.browser
    folder = w.fake.home / "Pictures"
    for i in range(30):
        picture(folder / f"shot {i:02}.png", "red" if i % 2 else "blue")
    (folder / "broken.png").write_bytes(b"not a picture")
    sign_in(w)
    go(w, "/home/steamos/Pictures")
    first = next(e for e in b.entries if e.name == "shot 00.png")
    last = next(e for e in b.entries if e.name == "shot 29.png")
    wait(lambda: b.previews.get(first))
    assert b.rows[first.path].icon().pixmap(96, 60).toImage().pixelColor(48, 30) == QColor("blue")
    QApplication.processEvents()
    assert not b.previews.get(last)  # off screen, so not fetched
    shot(w, "5-previews")
    b.search.setText("SHOT 2")
    assert len(names(w)) == 10
    b.view.scrollToBottom()
    wait(lambda: b.previews.get(last))
    b.view.selectAll()
    assert len(b.view.selected()) == 10  # Delete can't touch what the search hides
    b.search.setText("zzz")
    assert names(w) == [] and "zzz" in b.hint.text()

    b.toggle_pin("/home/steamos/Pictures")
    go(w, "/home/steamos")
    assert b.search.text() == "" and "notes.txt" in names(w)
    labels = [b.places.item(i).text() for i in range(b.places.count())]
    assert "★ Pictures" in labels
    assert engine.Settings().data["pins"] == {b.headset: ["/home/steamos/Pictures"]}
    b.toggle_pin("/home/steamos/Pictures")
    assert not b.pins()


def test_paste(window, tmp_path, monkeypatch):
    w, clipboard = window, QMimeData()

    class Clipboard:  # leave the real one alone
        mimeData = staticmethod(lambda: clipboard)
        image = staticmethod(lambda: image)
    monkeypatch.setattr("frameshuttle.ui.QGuiApplication.clipboard", Clipboard)
    sign_in(w)
    image = QImage()
    assert not w.browser.can_paste()
    w.browser.paste()
    assert not w.browser.transfers.jobs
    image = QImage(20, 10, QImage.Format_RGB32)
    image.fill(QColor("green"))
    clipboard.setImageData(image)
    w.browser.paste()
    wait(lambda: any(n.startswith("Pasted ") for n in names(w)))
    job = w.browser.transfers.jobs[0]
    assert QImage(str(next(w.fake.home.glob("Pasted *.png")))).size() == image.size()
    assert not os.path.exists(job.temp)
    (tmp_path / "copied.txt").write_text("hi")
    clipboard = QMimeData()
    clipboard.setUrls([QUrl.fromLocalFile(str(tmp_path / "copied.txt"))])
    w.browser.paste()
    wait(lambda: "copied.txt" in names(w))


def test_get_new_screenshots(window, tmp_path):
    w, b = window, window.browser
    remote = w.fake.home / ".local/share/Steam/userdata/1/760/remote"
    picture(remote / "440/screenshots/one.png")
    picture(remote / "570/screenshots/one.png", "blue", (800, 450))  # same name, different game
    out = tmp_path / "shots"
    b.settings.data["captures_dir"] = str(out)
    sign_in(w)
    b.shots.click()
    wait(lambda: b.transfers.jobs and b.transfers.jobs[-1].state == "done")
    assert sorted(p.name for p in out.iterdir()) == ["one (2).png", "one.png"]
    (out / "one.png").unlink()  # tidied away on the PC: must not come back
    picture(remote / "570/screenshots/two.png")
    wait(lambda: b.shots.isEnabled())
    b.shots.click()
    wait(lambda: len(b.transfers.jobs) == 2 and b.transfers.jobs[-1].state == "done")
    assert sorted(p.name for p in out.iterdir()) == ["one (2).png", "two.png"]
    b.shots.click()
    wait(lambda: "No new" in b.status.text())
    assert len(b.transfers.jobs) == 2 and not w.problems


def test_files_from_explorer(window, tmp_path):
    w = window
    server = extras.listen(w, w.receive)
    (tmp_path / "one.txt").write_text("1")
    # A second launch, as Explorer does it.
    code = "import sys; from frameshuttle import extras; sys.exit(0 if extras.hand_over(sys.argv[1:]) else 3)"
    second = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "one.txt")])
    wait(lambda: second.poll() is not None)
    assert second.returncode == 0 and w.pending and "1 item" in w.connect_page.message.text()
    sign_in(w)  # sent as soon as there's a connection
    wait(lambda: (w.fake.home / "Downloads/one.txt").exists() and not w.browser.transfers.job)
    server.close()
    assert not extras.hand_over([])


def test_launches_at_the_same_moment_share_one_window(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAMESHUTTLE_CONFIG", str(tmp_path / "cfg"))
    code = """if 1:
        import sys, time
        from PySide6.QtCore import QCoreApplication
        from frameshuttle import extras
        app = QCoreApplication([])
        lock = extras.claim([sys.argv[1]])
        if lock is None:
            sys.exit(0)
        time.sleep(1)  # as if the window were slow to open
        got = []
        server = extras.listen(app, got.extend)
        end = time.time() + 20
        while time.time() < end and len(got) < 2:
            app.processEvents()
            time.sleep(0.01)
        sys.exit(10 + len(got))"""
    runs = [subprocess.Popen([sys.executable, "-c", code, n]) for n in "abc"]
    assert sorted(r.wait(30) for r in runs) == [0, 0, 12]


def test_send_to_menu_shortcut(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    (tmp_path / "Microsoft/Windows/SendTo").mkdir(parents=True)
    old, new = tmp_path / "old.exe", tmp_path / "new.exe"
    old.write_bytes(b"")
    new.write_bytes(b"")
    monkeypatch.setattr(extras, "program", lambda: str(old))
    extras.set_send_to(True)
    assert extras.in_send_to()
    monkeypatch.setattr(extras, "program", lambda: str(new))
    extras.repair_send_to()
    from PySide6.QtCore import QFileInfo
    assert QFileInfo(str(extras._shortcut())).symLinkTarget().endswith("new.exe")
    extras.set_send_to(False)
    extras.repair_send_to()
    assert not extras.in_send_to()


@pytest.mark.parametrize("tag, expected", [("v99.0.0", "99.0.0"), ("v0.0.1", None), ("<b>x</b>", None)])
def test_update_check(tag, expected):
    import http.server
    import json

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"tag_name": tag}).encode())

        def log_message(self, *args):
            pass
    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        assert extras.newer_version(f"http://127.0.0.1:{server.server_port}/") == expected


def test_no_update_check_unless_asked(window, monkeypatch):
    calls = []
    monkeypatch.setattr(extras, "newer_version", lambda: calls.append(1) or "9.9.9")
    window.check_updates()
    assert not window.settings.data["updates"] and not calls
    window.browser.toggle_updates()
    wait(lambda: window.notice.isVisible())
    assert "9.9.9" in window.notice_text.text()
