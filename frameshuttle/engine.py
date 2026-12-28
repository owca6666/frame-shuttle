"""SFTP connection and file transfers. No UI code in here."""
import base64
import hashlib
import json
import os
import posixpath
import re
import shlex
import socket
import stat
import threading
from dataclasses import dataclass
from pathlib import Path

import paramiko

CHUNK = 256 * 1024
PART = ".frameshuttle-part"
KEY_COMMENT = "frame-shuttle"
STEAM_USERS = ".local/share/Steam/userdata"
REWIND = 1024 * 1024  # when resuming, resend the last stretch in case it wasn't safely written
MEDIA = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".mp4", ".mkv", ".webm", ".mov")


class Cancelled(Exception):
    pass


class HostKeyChanged(Exception):
    def __init__(self, fingerprint):
        super().__init__("The headset's identity has changed since you last connected.")
        self.fingerprint = fingerprint


class NeedPassword(Exception):
    pass


def config_dir():
    override = os.environ.get("FRAMESHUTTLE_CONFIG")
    base = Path(override) if override else Path(os.environ.get("APPDATA", Path.home())) / "FrameShuttle"
    base.mkdir(parents=True, exist_ok=True)
    return base


class Settings:
    def __init__(self):
        self.path = config_dir() / "settings.json"
        self.data = {"host": "frame", "port": 22, "user": "steamos", "remember": True, "hosts": {}, "keyed": [],
                     "previews": True, "updates": False, "captures_dir": "", "capture_folders": {}, "pins": {},
                     "leftovers": {}}
        self._lock = threading.Lock()
        try:
            self.data.update(json.loads(self.path.read_text("utf-8")))
        except (OSError, ValueError):
            pass

    def save(self):
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
            os.replace(tmp, self.path)


class Seen:
    """Remembers which headset screenshots were already copied, even if the PC copy is later moved."""

    def __init__(self, headset):
        self.path = config_dir() / "captures.json"
        self.headset = headset
        try:
            self.all = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.all = {}
        self.keys = set(self.all.get(headset, []))

    @staticmethod
    def key(entry):
        return f"{entry.path}|{entry.size}"

    def add(self, entry):
        self.keys.add(self.key(entry))

    def save(self):
        self.all[self.headset] = sorted(self.keys)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.all), "utf-8")
        os.replace(tmp, self.path)


@dataclass
class Entry:
    name: str
    path: str
    is_dir: bool
    size: int
    mtime: float
    is_link: bool = False


_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)


def windows_name(name):
    """Turn a Linux file name into one Windows accepts. Also stops '..' and '\\' escaping a folder."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not clean:
        clean = "_"
    return "_" + clean if _RESERVED.match(clean) else clean


def long_path(path):
    """Lift Windows' 260-character path limit."""
    p = os.path.abspath(path)
    if p.startswith("\\\\?\\"):
        return Path(p)
    return Path("\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p)


def unique_name(name, taken, is_dir=False):
    """'a.txt' -> 'a (2).txt' until it is not in `taken`."""
    if name not in taken:
        return name
    stem, ext = (name, "") if is_dir else os.path.splitext(name)
    n = 2
    while f"{stem} ({n}){ext}" in taken:
        n += 1
    return f"{stem} ({n}){ext}"


def fingerprint(key):
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _app_key():
    path = config_dir() / "id_ed25519"
    if not path.exists():
        from cryptography.hazmat.primitives import serialization as s
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        path.write_bytes(Ed25519PrivateKey.generate().private_bytes(
            s.Encoding.PEM, s.PrivateFormat.OpenSSH, s.NoEncryption()))
    return paramiko.Ed25519Key.from_private_key_file(str(path))


class Frame:
    """One SSH connection to the headset. Every thread should use its own channel from sftp()."""

    def __init__(self, settings):
        self.settings = settings
        self.transport = None
        self.home = "/"
        self.fingerprint = ""
        self._browse = None
        self._lock = threading.Lock()

    @property
    def connected(self):
        return bool(self.transport and self.transport.is_active() and self.transport.is_authenticated())

    def connect(self, host, port, user, password=None, remember=True, trust_new_key=False):
        self.close()
        sock = socket.create_connection((host, port), timeout=8)
        t = paramiko.Transport(sock, default_window_size=8 * 1024 * 1024)
        try:
            # AES-GCM is hardware accelerated on both ends, so prefer it over the CTR default.
            ciphers = t.get_security_options().ciphers
            t.get_security_options().ciphers = sorted(ciphers, key=lambda c: "gcm" not in c)
            t.banner_timeout = t.auth_timeout = 15
            t.start_client(timeout=15)
            key = t.get_remote_server_key()
            self.fingerprint = fingerprint(key)
            host_id = f"{host}:{port}"
            known = self.settings.data["hosts"].get(host_id)
            # Checked before the password is sent.
            if known and known != self.fingerprint and not trust_new_key:
                raise HostKeyChanged(self.fingerprint)

            login = f"{user}@{host_id}"
            keyed = login in self.settings.data["keyed"]
            if not password:
                if not keyed:
                    raise NeedPassword("Enter the password you set on the headset.")
                try:
                    t.auth_publickey(user, _app_key())
                except paramiko.AuthenticationException:
                    self.settings.data["keyed"].remove(login)
                    self.settings.save()
                    raise NeedPassword("The headset no longer remembers this PC. Enter the password again.")
            else:
                try:
                    t.auth_password(user, password)
                except paramiko.AuthenticationException:
                    raise NeedPassword("The headset did not accept that username and password.")
            t.set_keepalive(10)
            self.transport = t
            self._browse = self.sftp()
            self._browse.get_channel().settimeout(20)
            self.home = self._browse.normalize(".")
            if password and remember and not keyed:
                self._install_key()
                self.settings.data["keyed"].append(login)
            self.settings.data["hosts"][host_id] = self.fingerprint
            self.settings.data.update(host=host, port=port, user=user, remember=remember)
            self._sweep()
            self.settings.save()
        except BaseException:
            t.close()
            self.transport = None
            raise

    def _install_key(self):
        """Append this app's public key to authorized_keys, leaving existing entries alone."""
        key = _app_key()
        line = f"{key.get_name()} {key.get_base64()} {KEY_COMMENT}"
        folder = posixpath.join(self.home, ".ssh")
        path = posixpath.join(folder, "authorized_keys")
        s = self._browse
        try:
            s.stat(folder)
        except FileNotFoundError:
            s.mkdir(folder, 0o700)
        try:
            with s.open(path, "rb") as f:
                old = f.read()
            created = False
        except FileNotFoundError:
            old, created = b"", True
        if key.get_base64().encode() in old:
            return
        with s.open(path, "ab") as f:
            f.write((b"\n" if old and not old.endswith(b"\n") else b"") + line.encode() + b"\n")
        if created:
            s.chmod(path, 0o600)

    def leave(self, part, headset):
        """Note an unfinished file we couldn't delete, to remove it the next time we connect."""
        self.settings.data["leftovers"].setdefault(headset, []).append(part)
        self.settings.save()

    def _sweep(self):
        for part in self.settings.data["leftovers"].pop(self.fingerprint, []):
            if part.endswith(PART):
                try:
                    self._browse.remove(part)
                except OSError:
                    pass

    def close(self):
        t, self.transport, self._browse = self.transport, None, None
        if t:
            t.close()

    def sftp(self):
        if not self.transport:
            raise ConnectionError("Not connected to the headset.")
        client = paramiko.SFTPClient.from_transport(
            self.transport, window_size=8 * 1024 * 1024, max_packet_size=2 ** 18)
        client.get_channel().settimeout(30)
        return client

    # ---- browsing (serialised on one channel) ----
    def _entry(self, s, folder, a):
        path = posixpath.join(folder, a.filename)
        link = stat.S_ISLNK(a.st_mode or 0)
        if link:
            try:
                target = s.stat(path)
            except OSError:
                target = a
            return Entry(a.filename, path, stat.S_ISDIR(target.st_mode or 0),
                         target.st_size or 0, a.st_mtime or 0, True)
        return Entry(a.filename, path, stat.S_ISDIR(a.st_mode or 0), a.st_size or 0, a.st_mtime or 0)

    def listdir(self, path):
        with self._lock:
            if not self._browse:
                raise ConnectionError("Not connected to the headset.")
            entries = [self._entry(self._browse, path, a) for a in self._browse.listdir_attr(path)]
        return sorted(entries, key=lambda e: (not e.is_dir, e.name.lower()))

    def places(self):
        """Useful folders that exist on this headset, as (label, path)."""
        found = [("Home", self.home)]

        def add(label, path):
            try:
                with self._lock:
                    if stat.S_ISDIR(self._browse.stat(path).st_mode):
                        found.append((label, path))
            except OSError:
                pass

        for name in ("Downloads", "Pictures", "Videos", "Music", "Documents", "Desktop"):
            add(name, posixpath.join(self.home, name))
        add("Sideloaded games", posixpath.join(self.home, "devkit-game"))

        for account in self._subdirs(posixpath.join(self.home, STEAM_USERS)):
            add("Steam screenshots", posixpath.join(account.path, "760/remote"))
        # SteamOS mounts cards at /run/media/<label> or /run/media/<user>/<label>.
        user = posixpath.basename(self.home)
        for mount in self._subdirs("/run/media"):
            for card in (self._subdirs(mount.path) if mount.name in (user, "deck") else [mount]):
                add(f"Card: {card.name}", card.path)
        return found

    def _subdirs(self, path):
        try:
            return [e for e in self.listdir(path) if e.is_dir]
        except (FileNotFoundError, PermissionError):
            return []

    def inbox(self):
        """Where files sent from outside the window go."""
        path = posixpath.join(self.home, "Downloads")
        try:
            with self._lock:
                if stat.S_ISDIR(self._browse.stat(path).st_mode):
                    return path
        except FileNotFoundError:
            pass
        return self.home

    def captures(self, extra=()):
        """Screenshots and recordings: Steam's own, the usual capture folders, and any in `extra`.

        The whole Videos folder is deliberately not included, as it may hold films sent from the PC.
        Steam's background recordings aren't either: they are fragments until exported from Steam.
        """
        folders = [posixpath.join(app.path, "screenshots")
                   for account in self._subdirs(posixpath.join(self.home, STEAM_USERS))
                   for app in self._subdirs(posixpath.join(account.path, "760/remote"))]
        folders += [posixpath.join(self.home, f) for f in (
            "Pictures/Screenshots", "Videos/Screencasts", "Videos/Recordings", "Videos/SteamFrame",
            "Videos/framecorder", "Videos/framecorder/clips")]
        found = {}
        for folder in [*folders, *extra]:
            try:
                entries = self.listdir(folder)
            except (FileNotFoundError, PermissionError):
                continue
            for e in entries:
                if not e.is_dir and e.name.lower().endswith(MEDIA) and not e.name.startswith("."):
                    found[e.path] = e
        return list(found.values())

    def free_space(self, path):
        """Free bytes at `path`, or None if the headset won't say."""
        try:
            ch = self.transport.open_session(timeout=8)
            try:
                ch.settimeout(8)
                ch.exec_command(f"df -B1 --output=avail -- {shlex.quote(path)}")
                return int(ch.makefile("rb").read().split()[-1])
            finally:
                ch.close()
        except Exception:
            return None

    def mkdir(self, path):
        with self._lock:
            self._browse.mkdir(path)

    def rename(self, old, new):
        with self._lock:
            try:
                self._browse.lstat(new)
            except FileNotFoundError:
                self._browse.rename(old, new)
                return
        raise FileExistsError(f"“{posixpath.basename(new)}” already exists.")

    def delete(self, entry):
        """Permanently delete. Links are removed, never followed."""
        with self._lock:
            self._delete(self._browse, entry)

    def _delete(self, s, e):
        if e.is_link or not e.is_dir:
            s.remove(e.path)
            return
        for a in s.listdir_attr(e.path):
            self._delete(s, self._entry(s, e.path, a))
        s.rmdir(e.path)


# ---- transfers ----

def scan_local(path, rel=None):
    """Yield (local path, posix relative path, is_dir, size). Links to folders are skipped."""
    path = Path(path)
    rel = rel or path.name
    if path.is_dir():
        yield path, rel, True, 0
        for child in sorted(path.iterdir()):
            if child.is_dir() and (child.is_symlink() or child.is_junction()):
                continue
            yield from scan_local(child, f"{rel}/{child.name}")
    else:
        yield path, rel, False, path.stat().st_size


def scan_remote(frame, sftp, entry, rel=None, check=lambda: None):
    """Yield (Entry, windows relative path). Links to folders inside `entry` are skipped."""
    check()
    rel = rel or windows_name(entry.name)
    yield entry, rel
    if not entry.is_dir:
        return
    taken = set()
    for a in sftp.listdir_attr(entry.path):
        child = frame._entry(sftp, entry.path, a)
        if child.is_link and child.is_dir:
            continue
        # Names differing only by case are distinct on Linux but collide on Windows.
        name = windows_name(child.name)
        stem, ext = (name, "") if child.is_dir else os.path.splitext(name)
        n = 2
        while name.lower() in taken:
            name = f"{stem} ({n}){ext}"
            n += 1
        taken.add(name.lower())
        yield from scan_remote(frame, sftp, child, f"{rel}\\{name}", check)


class Job:
    """One drop: any number of files and folders in one direction.

    If the connection drops, run() raises but keeps its place: call it again once reconnected and
    it continues, including part-way through a file.
    """

    def __init__(self, frame, direction, sources, dest, on_progress=None, on_conflict=None, on_file=None):
        self.frame, self.direction = frame, direction
        self.headset = frame.fingerprint
        self.sources, self.dest = list(sources), dest
        self.on_progress = on_progress or (lambda done, total, name: None)
        # Called with clashing names; returns "replace", "both" or "cancel".
        self.on_conflict = on_conflict or (lambda names: "both")
        self.on_file = on_file or (lambda source: None)
        self.cancel = threading.Event()
        self.done = self.total = self.files = 0
        self._plan, self._at, self._base = None, 0, 0
        self._part = self._mark = None  # the unfinished file, and what its source looked like
        self.lost = False

    def _check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def _resolve(self, names, existing, fold=False):
        """Map source index -> destination name after asking about clashes."""
        norm = str.lower if fold else str
        taken = {norm(n) for n in existing}
        clashes = [n for n, _ in names if norm(n) in taken]
        choice = self.on_conflict(clashes) if clashes else "replace"
        if choice == "cancel":
            raise Cancelled()
        result, used = [], set()
        for name, is_dir in names:
            avoid = used | (taken if choice == "both" else set())
            stem, ext = (name, "") if is_dir else os.path.splitext(name)
            new, n = name, 2
            while norm(new) in avoid:
                new = f"{stem} ({n}){ext}"
                n += 1
            used.add(norm(new))
            result.append(new)
        return result

    def run(self):
        up = self.direction == "up"
        self.lost = False
        transport = self.frame.transport
        sftp = None
        try:
            sftp = self.frame.sftp()
            if self._plan is None:
                self._plan = (self._plan_upload if up else self._plan_download)(sftp)
            self.done = self._base
            while self._at < len(self._plan):
                self._check()
                (self._put if up else self._get)(sftp, *self._plan[self._at])
                self._at += 1
        except BaseException as e:
            if self.cancel.is_set():
                self.abandon(sftp)
                raise Cancelled() from e
            self.lost = (isinstance(e, (EOFError, ConnectionError, TimeoutError, paramiko.SSHException))
                         or not transport or not transport.is_active())
            if not self.lost:
                self.abandon(sftp)
            raise
        finally:
            if sftp:
                sftp.close()

    def abandon(self, sftp=None):
        """Delete the unfinished file, if any. Finished files stay."""
        part, self._part, self._mark = self._part, None, None
        self.done = self._base
        if part is None:
            return
        if self.direction == "down":
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            return
        try:
            if self.frame.fingerprint != self.headset:
                raise ConnectionError
            (sftp or self.frame.sftp()).remove(part)
        except FileNotFoundError:
            pass
        except Exception:
            self.frame.leave(part, self.headset)

    def _progress(self, position, name):
        self.done = self._base + position
        self.on_progress(self.done, self.total, name)

    def _finish(self, size, source):
        self._part = self._mark = None
        self._base += size
        self.done = self._base
        self.files += 1
        self.on_file(source)

    def _offset(self, part, mark, size_of):
        """Where to continue `part` from: 0 unless this job already started it from the same source."""
        offset = 0
        if self._part == part and self._mark == mark:
            try:
                offset = max(0, size_of() - REWIND)
            except FileNotFoundError:
                pass
        self._part, self._mark = part, mark
        return offset if offset < mark[0] else 0

    def _plan_upload(self, s):
        existing = {a.filename for a in s.listdir_attr(self.dest)}
        sources = [long_path(p) for p in self.sources]
        names = self._resolve([(p.name or "Drive " + p.drive[-2:-1], p.is_dir()) for p in sources], existing)
        plan = []
        for src, name in zip(sources, names):
            for item in scan_local(src, name):
                self._check()
                plan.append(item)
        self.total = sum(i[3] for i in plan)
        free = self.frame.free_space(self.dest)
        if free is not None and self.total > free:
            raise OSError(f"Not enough space on the headset: this needs {human(self.total)}, "
                          f"and {human(free)} is free.")
        return plan

    def _put(self, s, local, rel, is_dir, _):
        target = posixpath.join(self.dest, rel)
        try:
            there = stat.S_ISDIR(s.stat(target).st_mode)
        except FileNotFoundError:
            there = None
        if is_dir:
            if there is False:
                raise OSError(f"Can't replace the file “{rel}” with a folder.")
            if there is None:
                s.mkdir(target)
            return
        if there:
            raise OSError(f"Can't replace the folder “{rel}” with a file.")
        # Write beside the target, then swap in, so a dropped connection never leaves a half file.
        part = target + PART
        with open(local, "rb") as src:
            info = os.fstat(src.fileno())
            sent = self._offset(part, (info.st_size, info.st_mtime), lambda: s.stat(part).st_size)
            with s.open(part, "r+b" if sent else "wb") as dst:
                src.seek(sent)
                dst.seek(sent)
                dst.set_pipelined(True)
                while data := src.read(CHUNK):
                    self._check()
                    dst.write(data)
                    sent += len(data)
                    self._progress(sent, local.name)
        if s.stat(part).st_size != sent:
            raise OSError(f"“{local.name}” did not arrive complete.")
        s.utime(part, (info.st_mtime, info.st_mtime))
        s.posix_rename(part, target)
        self._finish(sent, local)

    def _plan_download(self, s):
        dest = long_path(self.dest)
        names = self._resolve([(windows_name(e.name), e.is_dir) for e in self.sources],
                              os.listdir(dest), fold=True)
        plan = []
        for entry, name in zip(self.sources, names):
            plan.extend((e, dest / rel) for e, rel in scan_remote(self.frame, s, entry, name, self._check))
        self.total = sum(e.size for e, _ in plan if not e.is_dir)
        return plan

    def _get(self, s, entry, target):
        if entry.is_dir:
            target.mkdir(exist_ok=True)
            return
        part = target.with_name(target.name + PART)
        with s.open(entry.path, "rb") as src:
            info = src.stat()
            size = info.st_size
            got = self._offset(part, (size, info.st_mtime), lambda: part.stat().st_size)
            with open(part, "r+b" if got else "wb") as dst:
                src.seek(got)
                dst.seek(got)
                src.prefetch(size, 64)
                while data := src.read(CHUNK):
                    self._check()
                    dst.write(data)
                    got += len(data)
                    self._progress(got, entry.name)
        if got != size:
            raise OSError(f"“{entry.name}” did not arrive complete.")
        os.utime(part, (entry.mtime, entry.mtime))
        os.replace(part, target)
        self._finish(got, entry)


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" or n >= 100 else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def discover(timeout=3.0):
    """Find headsets advertising Valve's devkit service. Returns [(name, ip)]."""
    from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    found = {}

    class Listener(ServiceListener):
        def add_service(self, zc, kind, name):
            info = zc.get_service_info(kind, name, 2000)
            if info:
                for ip in info.parsed_addresses():
                    if ":" not in ip:
                        found[ip] = (info.server or name).split(".")[0]

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    try:
        zc = Zeroconf()
    except OSError:
        return []
    try:
        ServiceBrowser(zc, "_steamos-devkit._tcp.local.", Listener())
        threading.Event().wait(timeout)
    finally:
        zc.close()
    return [(name, ip) for ip, name in found.items()]
