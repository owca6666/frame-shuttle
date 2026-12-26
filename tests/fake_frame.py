"""A stand-in headset: a real SSH/SFTP server on localhost, backed by a temp folder."""
import os
import posixpath
import socket
import sys
import threading
from pathlib import Path

import paramiko
from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface

USER, PASSWORD = "steamos", "test-only"


class _FS(SFTPServerInterface):
    def __init__(self, server, root):
        super().__init__(server)
        self.root = root

    def _p(self, path):
        return self.root / posixpath.normpath("/" + path).lstrip("/")

    def canonicalize(self, path):
        return posixpath.normpath(posixpath.join("/home/steamos", path))

    def _try(self, fn):
        try:
            return fn()
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def list_folder(self, path):
        def go():
            out = []
            for n in os.listdir(self._p(path)):
                out.append(SFTPAttributes.from_stat(os.lstat(self._p(path) / n), n))
            return out
        return self._try(go)

    def stat(self, path):
        return self._try(lambda: SFTPAttributes.from_stat(os.stat(self._p(path))))

    def lstat(self, path):
        return self._try(lambda: SFTPAttributes.from_stat(os.lstat(self._p(path))))

    def open(self, path, flags, attr):
        def go():
            fd = os.open(self._p(path), flags | os.O_BINARY, 0o666)
            mode = "ab" if flags & os.O_APPEND else "r+b" if flags & os.O_RDWR else "wb" if flags & os.O_WRONLY else "rb"
            f = os.fdopen(fd, mode)
            h = SFTPHandle(flags)
            h.readfile = h.writefile = f
            h.stat = lambda: SFTPAttributes.from_stat(os.fstat(f.fileno()))
            return h
        return self._try(go)

    def _ok(self, fn):
        return self._try(lambda: fn() and None) or paramiko.SFTP_OK

    def remove(self, path):
        return self._ok(lambda: os.remove(self._p(path)))

    def rename(self, a, b):
        return self._ok(lambda: os.rename(self._p(a), self._p(b)))

    def posix_rename(self, a, b):
        return self._ok(lambda: os.replace(self._p(a), self._p(b)))

    def mkdir(self, path, attr):
        return self._ok(lambda: os.mkdir(self._p(path)))

    def rmdir(self, path):
        return self._ok(lambda: os.rmdir(self._p(path)))

    def chattr(self, path, attr):
        def go():
            if attr.st_mtime is not None:
                os.utime(self._p(path), (attr.st_atime, attr.st_mtime))
        return self._ok(go)


class _Auth(paramiko.ServerInterface):
    def __init__(self, fake):
        self.fake = fake

    def check_auth_password(self, user, password):
        ok = user == USER and password == PASSWORD
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def check_auth_publickey(self, user, key):
        f = self.fake.home / ".ssh/authorized_keys"
        ok = user == USER and f.exists() and key.get_base64() in f.read_text()
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def get_allowed_auths(self, user):
        return "publickey,password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        if self.fake.free is None:
            return False

        def reply():
            channel.sendall(b"Avail\n%d\n" % self.fake.free)
            channel.send_exit_status(0)
            channel.close()
        threading.Timer(0.05, reply).start()
        return True


class FakeFrame:
    def __init__(self, root, port=0):
        self.root = Path(root)
        self.home = self.root / "home/steamos"
        for d in ("Downloads", "Pictures", "Videos", "Documents"):
            (self.home / d).mkdir(parents=True, exist_ok=True)
        (self.root / "run/media/SD512").mkdir(parents=True, exist_ok=True)
        self.free = 10 ** 12
        self.key = paramiko.ECDSAKey.generate()
        self.transports = []
        self.sock = socket.create_server(("127.0.0.1", port))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            t = paramiko.Transport(conn)
            t.add_server_key(self.key)
            t.set_subsystem_handler("sftp", SFTPServer, _FS, self.root)
            self.transports.append(t)
            try:
                t.start_server(server=_Auth(self))
            except Exception:
                pass

    def drop_connections(self):
        for t in self.transports:
            t.close()

    def close(self):
        self.sock.close()
        self.drop_connections()


if __name__ == "__main__":
    f = FakeFrame(sys.argv[1], 2222)
    print("Fake Frame on 127.0.0.1:2222, user", USER, flush=True)
    threading.Event().wait()
