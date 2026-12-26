import os
import time

import pytest

from fake_frame import PASSWORD, USER, FakeFrame
from frameshuttle import engine
from frameshuttle.engine import Cancelled, Frame, HostKeyChanged, Job, NeedPassword, Settings, windows_name


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAMESHUTTLE_CONFIG", str(tmp_path / "cfg"))
    f = FakeFrame(tmp_path / "headset")
    yield f
    f.close()


@pytest.fixture
def frame(fake):
    f = Frame(Settings())
    f.connect("127.0.0.1", fake.port, USER, PASSWORD)
    yield f
    f.close()


def entry(frame, folder, name):
    return next(e for e in frame.listdir(folder) if e.name == name)


def no_parts(root):
    return not list(root.rglob("*" + engine.PART))


def test_password_then_remembered_key(fake):
    with pytest.raises(NeedPassword):
        Frame(Settings()).connect("127.0.0.1", fake.port, USER)
    with pytest.raises(NeedPassword):
        Frame(Settings()).connect("127.0.0.1", fake.port, USER, "wrong")
    (fake.home / ".ssh").mkdir()
    (fake.home / ".ssh/authorized_keys").write_text("ssh-ed25519 AAAA someone-else")
    Frame(Settings()).connect("127.0.0.1", fake.port, USER, PASSWORD)
    f = Frame(Settings())
    f.connect("127.0.0.1", fake.port, USER)
    assert f.home == "/home/steamos"
    lines = (fake.home / ".ssh/authorized_keys").read_text().splitlines()
    assert lines[0] == "ssh-ed25519 AAAA someone-else" and len(lines) == 2
    assert PASSWORD not in (engine.config_dir() / "settings.json").read_text()


def test_changed_host_key_is_refused(fake, frame):
    import paramiko
    fake.key = paramiko.ECDSAKey.generate()
    f = Frame(Settings())
    with pytest.raises(HostKeyChanged):
        f.connect("127.0.0.1", fake.port, USER, PASSWORD)
    f.connect("127.0.0.1", fake.port, USER, PASSWORD, trust_new_key=True)
    assert f.connected


def test_round_trip_tree(fake, frame, tmp_path):
    src = tmp_path / "My game żółć"
    (src / "sub/empty").mkdir(parents=True)
    blob = os.urandom(3_000_001)
    (src / "sub/big.bin").write_bytes(blob)
    (src / "zero.txt").write_bytes(b"")
    os.utime(src / "zero.txt", (1_600_000_000, 1_600_000_000))
    seen = []
    job = Job(frame, "up", [src], "/home/steamos/Downloads", lambda d, t, n: seen.append((d, t)))
    job.run()
    got = fake.home / "Downloads" / src.name
    assert (got / "sub/big.bin").read_bytes() == blob
    assert (got / "sub/empty").is_dir() and (got / "zero.txt").stat().st_mtime == 1_600_000_000
    assert seen[-1] == (3_000_001, 3_000_001) and job.files == 2

    out = tmp_path / "out"
    out.mkdir()
    Job(frame, "down", [entry(frame, "/home/steamos/Downloads", src.name)], out).run()
    assert (out / src.name / "sub/big.bin").read_bytes() == blob
    assert (out / src.name / "sub/empty").is_dir()
    assert no_parts(tmp_path)


@pytest.mark.parametrize("choice", ["replace", "both", "cancel"])
def test_conflicts(fake, frame, tmp_path, choice):
    (fake.home / "Downloads/a.txt").write_text("old")
    (tmp_path / "a.txt").write_text("new")
    asked = []
    job = Job(frame, "up", [tmp_path / "a.txt"], "/home/steamos/Downloads",
              on_conflict=lambda n: asked.append(n) or choice)
    if choice == "cancel":
        with pytest.raises(Cancelled):
            job.run()
    else:
        job.run()
    assert asked == [["a.txt"]]
    assert (fake.home / "Downloads/a.txt").read_text() == ("new" if choice == "replace" else "old")
    assert (fake.home / "Downloads/a (2).txt").exists() == (choice == "both")


def test_cancel_and_lost_connection_leave_no_partial(fake, frame, tmp_path):
    (tmp_path / "big.bin").write_bytes(os.urandom(20_000_000))
    old = fake.home / "Downloads/big.bin"
    old.write_text("keep me")
    job = Job(frame, "up", [tmp_path / "big.bin"], "/home/steamos/Downloads", on_conflict=lambda n: "replace")
    job.on_progress = lambda d, t, n: job.cancel.set()
    with pytest.raises(Cancelled):
        job.run()
    assert old.read_text() == "keep me" and no_parts(fake.root)

    (fake.home / "Videos/v.bin").write_bytes(os.urandom(20_000_000))
    out = tmp_path / "out"
    out.mkdir()
    down = Job(frame, "down", [entry(frame, "/home/steamos/Videos", "v.bin")], out)
    down.on_progress = lambda d, t, n: fake.drop_connections()
    start = time.time()
    with pytest.raises(Exception):
        down.run()
    assert time.time() - start < 40
    assert list(out.iterdir()) == []


def test_not_enough_space(fake, frame, tmp_path):
    fake.free = 10
    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    with pytest.raises(OSError, match="Not enough space"):
        Job(frame, "up", [tmp_path / "a.bin"], "/home/steamos").run()
    assert not (fake.home / "a.bin").exists()


def test_places_rename_delete(fake, frame):
    assert {"Home", "Downloads", "Card: SD512"} <= {n for n, _ in frame.places()}
    frame.mkdir("/home/steamos/new")
    (fake.home / "new/x").write_text("x")
    (fake.home / "taken").write_text("t")
    with pytest.raises(FileExistsError):
        frame.rename("/home/steamos/new", "/home/steamos/taken")
    frame.rename("/home/steamos/new", "/home/steamos/n2")
    frame.delete(entry(frame, "/home/steamos", "n2"))
    assert not (fake.home / "n2").exists()


def test_windows_names():
    assert windows_name("a:b?.txt") == "a_b_.txt"
    assert windows_name("..\\..\\evil") == ".._.._evil"
    assert windows_name("..") == "_" and windows_name("CON.txt") == "_CON.txt"


@pytest.mark.parametrize("background", [False, True])
def test_explorer_drop(fake, frame, tmp_path, background):
    """Hand the drag object to the real Windows folder drop target, as Explorer does."""
    import pythoncom
    from win32com.shell import shell
    from frameshuttle import dragout
    from frameshuttle.dragout import RemoteFiles
    pythoncom.OleInitialize()
    d = fake.home / "Pictures/Trip"
    (d / "day 1").mkdir(parents=True)
    blob = os.urandom(5_000_003)
    (d / "day 1/pic.png").write_bytes(blob)
    (d / "empty.txt").write_bytes(b"")
    out = tmp_path / "explorer"
    out.mkdir()
    data = RemoteFiles(frame, [entry(frame, "/home/steamos/Pictures", "Trip")])
    data.set_async(background)
    obj = pythoncom.ObjectFromAddress(data.pointer, pythoncom.IID_IDataObject)
    desktop = shell.SHGetDesktopFolder()
    pidl = desktop.ParseDisplayName(0, None, str(out))[1]
    folder = desktop.BindToObject(pidl, None, shell.IID_IShellFolder)
    target = folder.CreateViewObject(0, pythoncom.IID_IDropTarget)
    effect = target.DragEnter(obj, 1, (0, 0), 1)
    assert effect == 1
    target.Drop(obj, 1, (0, 0), 1)
    end = time.time() + 20
    pic = out / "Trip/day 1/pic.png"
    # Windows creates the file at full size first, so wait for its end-of-copy signal.
    while time.time() < end and (data._busy or not pic.exists()):
        pythoncom.PumpWaitingMessages()
        time.sleep(0.02)
    assert data.error is None
    assert pic.read_bytes() == blob
    assert (out / "Trip/empty.txt").exists()
    # Everything must be let go of afterwards, or each drag would leak a connection.
    del obj, target
    data._release()
    end = time.time() + 10
    while time.time() < end and dragout._alive:
        pythoncom.PumpWaitingMessages()
        time.sleep(0.02)
    assert not dragout._alive


def test_long_windows_paths(fake, frame, tmp_path):
    deep = fake.root / "home/steamos/Documents"
    rel = "/".join(["d" * 60] * 4)
    from frameshuttle.engine import long_path
    os.makedirs(long_path(deep / rel))
    (long_path(deep / rel) / "f.txt").write_text("deep")
    fake.root = long_path(fake.root)
    out = tmp_path / "out"
    out.mkdir()
    frame.close()
    frame.connect("127.0.0.1", fake.port, USER)
    Job(frame, "down", [entry(frame, "/home/steamos/Documents", "d" * 60)], out).run()
    assert (long_path(out / rel) / "f.txt").read_text() == "deep"
    Job(frame, "up", [out / ("d" * 60)], "/home/steamos/Videos").run()
    assert (long_path(fake.home / "Videos" / rel) / "f.txt").read_text() == "deep"
