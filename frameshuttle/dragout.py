"""Drag headset files straight into Explorer.

The files don't exist on this PC yet, so we offer Windows "virtual files": a list of names and
sizes, plus a stream per file that Explorer reads after the drop. Nothing downloads until then,
no temporary copy is made, and Explorer shows its own progress and replace dialogs.

The COM objects are built with ctypes. (pywin32's IDataObject wrapper corrupts the heap here.)
"""
import ctypes as C
import uuid
from ctypes import wintypes as W

from .engine import scan_remote, unique_name, windows_name

ole32, shell32 = C.OleDLL("ole32"), C.OleDLL("shell32")
kernel32, user32 = C.WinDLL("kernel32"), C.WinDLL("user32")
kernel32.GlobalAlloc.restype = kernel32.GlobalLock.restype = C.c_void_p
kernel32.GlobalAlloc.argtypes = [W.UINT, C.c_size_t]
kernel32.GlobalLock.argtypes = kernel32.GlobalUnlock.argtypes = [C.c_void_p]
user32.RegisterClipboardFormatW.argtypes = [W.LPCWSTR]
ole32.DoDragDrop.argtypes = [C.c_void_p, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
ole32.DoDragDrop.restype = C.c_long

S_OK, S_FALSE = 0, 1
E_NOTIMPL, E_NOINTERFACE, E_FAIL = -0x7FFFBFFF, -0x7FFFBFFE, -0x7FFFBFFB
DV_E_FORMATETC, STG_E_READFAULT = -0x7FFBFF9C, -0x7FFCFFE2
OLE_E_ADVISENOTSUPPORTED = -0x7FFBFFFD
DRAGDROP_S_DROP, DRAGDROP_S_CANCEL, DRAGDROP_S_USEDEFAULTCURSORS = 0x40100, 0x40101, 0x40102
TYMED_HGLOBAL, TYMED_ISTREAM = 1, 4
CF_DESCRIPTOR = user32.RegisterClipboardFormatW("FileGroupDescriptorW")
CF_CONTENTS = user32.RegisterClipboardFormatW("FileContents")
MAX_REL = 259


def _iid(s):
    return uuid.UUID(s).bytes_le


IID_IUnknown = _iid("00000000-0000-0000-C000-000000000046")
IID_IDataObject = _iid("0000010E-0000-0000-C000-000000000046")
IID_IDropSource = _iid("00000121-0000-0000-C000-000000000046")
IID_ISequentialStream = _iid("0C733A30-2A1C-11CE-ADE5-00AA0044773D")
IID_IStream = _iid("0000000C-0000-0000-C000-000000000046")
IID_IAsync = _iid("3D8B0590-F691-11D2-8EA9-006097DF5BD4")


class FORMATETC(C.Structure):
    _fields_ = [("cf", W.WORD), ("ptd", C.c_void_p), ("aspect", W.DWORD), ("index", C.c_long), ("tymed", W.DWORD)]


class STGMEDIUM(C.Structure):
    _fields_ = [("tymed", W.DWORD), ("handle", C.c_void_p), ("release", C.c_void_p)]


class FILEDESCRIPTOR(C.Structure):
    _fields_ = [("flags", W.DWORD), ("clsid", C.c_byte * 16), ("sizel", C.c_long * 2), ("point", C.c_long * 2),
                ("attributes", W.DWORD), ("created", W.FILETIME), ("accessed", W.FILETIME), ("written", W.FILETIME),
                ("size_high", W.DWORD), ("size_low", W.DWORD), ("name", W.WCHAR * 260)]


class STATSTG(C.Structure):
    _fields_ = [("name", C.c_void_p), ("type", W.DWORD), ("size", C.c_ulonglong), ("times", W.FILETIME * 3),
                ("mode", W.DWORD), ("locks", W.DWORD), ("clsid", C.c_byte * 16), ("state", W.DWORD), ("res", W.DWORD)]


_P, _L, _D = C.c_void_p, C.c_long, W.DWORD
_alive = {}  # keeps Python objects alive while Windows holds references


class ComObject:
    """interfaces: list of (iids, [(argtypes, method), ...]) with IUnknown added automatically."""

    def __init__(self, interfaces):
        self._refs = 1
        self._pointers = []
        for iids, methods in interfaces:
            table = [C.WINFUNCTYPE(_L, _P, _P, C.POINTER(_P))(self._query),
                     C.WINFUNCTYPE(C.c_ulong, _P)(self._addref), C.WINFUNCTYPE(C.c_ulong, _P)(self._release)]
            table += [C.WINFUNCTYPE(_L, _P, *args)(self._guard(fn)) for args, fn in methods]
            vtable = (_P * len(table))(*[C.cast(f, _P).value for f in table])
            instance = (_P * 1)(C.addressof(vtable))
            self._pointers.append((iids, C.addressof(instance), (table, vtable, instance)))
        _alive[id(self)] = self

    @property
    def pointer(self):
        return self._pointers[0][1]

    def _guard(self, fn):
        def call(this, *args):
            try:
                result = fn(*args)
                return S_OK if result is None else result
            except Exception as e:  # never let an exception cross into Windows
                self.failed(e)
                return E_FAIL
        return call

    def failed(self, e):
        pass

    def released(self):
        pass

    def _query(self, this, iid, out):
        wanted = C.string_at(iid, 16)
        for iids, pointer, _ in self._pointers:
            if wanted in iids or wanted == IID_IUnknown:
                out[0] = pointer
                self._refs += 1
                return S_OK
        out[0] = None
        return E_NOINTERFACE

    def _addref(self, this=None):
        self._refs += 1
        return self._refs

    def _release(self, this=None):
        self._refs -= 1
        if self._refs == 0:
            self.released()
            _graveyard.append(_alive.pop(id(self), None))
            # The callback being executed must outlive this call, so free older objects only.
            del _graveyard[:-8]
        return max(self._refs, 0)


_graveyard = []


def _no(*args):
    return E_NOTIMPL


class RemoteStream(ComObject):
    """Read-only IStream over one headset file."""

    def __init__(self, owner, entry):
        self.owner, self.entry = owner, entry
        self.file, self.pos = None, 0
        owner._addref()
        super().__init__([((IID_IStream, IID_ISequentialStream), [
            ((_P, _D, C.POINTER(_D)), self.read), ((_P, _D, _P), _no),
            ((C.c_longlong, _D, C.POINTER(C.c_ulonglong)), self.seek), ((C.c_ulonglong,), _no),
            ((_P, C.c_ulonglong, _P, _P), _no), ((_D,), _no), ((), _no),
            ((C.c_ulonglong, C.c_ulonglong, _D), _no), ((C.c_ulonglong, C.c_ulonglong, _D), _no),
            ((C.POINTER(STATSTG), _D), self.stat), ((_P,), _no)])])

    def _open(self):
        self.file = self.owner.sftp.open(self.entry.path, "rb")
        if self.pos:
            self.file.seek(self.pos)
        else:
            self.file.prefetch(self.entry.size, 64)

    def read(self, buffer, count, got):
        if got:
            got[0] = 0
        want = min(count, self.entry.size - self.pos)
        if want > 0:
            try:
                if self.file is None:
                    self._open()
                data = self.file.read(want)
                if not data:
                    raise OSError("the file ended early")
            except Exception as e:
                self.failed(e)
                return STG_E_READFAULT
            C.memmove(buffer, data, len(data))
            self.pos += len(data)
            if got:
                got[0] = len(data)
            want = len(data)
        return S_OK if want == count else S_FALSE

    def seek(self, offset, origin, out):
        new = offset + (0, self.pos, self.entry.size)[origin]
        if new != self.pos:
            self._shut()
            self.pos = new
        if out:
            out[0] = new

    def stat(self, out, flags):
        out[0] = STATSTG(type=2, size=self.entry.size)

    def failed(self, e):
        self.owner.failed(f"{self.entry.name}: {e or type(e).__name__}")

    def _shut(self):
        if self.file is not None:
            try:
                self.file.close()
            except Exception:
                pass
            self.file = None

    def released(self):
        self._shut()
        self.owner._release()


class RemoteFiles(ComObject):
    """IDataObject offering the dragged entries. Lives until Explorer finishes with it."""

    def __init__(self, frame, entries, on_error=lambda message: None):
        self.frame, self.entries, self.on_error = frame, entries, on_error
        self.error = None
        self._sftp = self._items = None
        self._async = self._busy = False
        fe = C.POINTER(FORMATETC)
        super().__init__([
            ((IID_IDataObject,), [
                ((fe, C.POINTER(STGMEDIUM)), self.get_data), ((_P, _P), _no), ((fe,), self.query),
                ((_P, _P), _no), ((_P, _P, _L), _no), ((_D, C.POINTER(_P)), self.formats),
                ((_P, _D, _P, _P), lambda *a: OLE_E_ADVISENOTSUPPORTED), ((_D,), lambda *a: OLE_E_ADVISENOTSUPPORTED),
                ((_P,), lambda *a: OLE_E_ADVISENOTSUPPORTED)]),
            # Lets Explorer copy on a background thread instead of freezing during the transfer.
            ((IID_IAsync,), [
                ((_L,), self.set_async), ((C.POINTER(_L),), self.get_async), ((_P,), self.start),
                ((C.POINTER(_L),), self.in_operation), ((_L, _P, _D), self.end)])])

    @property
    def sftp(self):
        if self._sftp is None:
            self._sftp = self.frame.sftp()
        return self._sftp

    @property
    def items(self):
        if self._items is None:
            items, tops = [], set()
            for e in self.entries:
                top = unique_name(windows_name(e.name), tops, e.is_dir)
                tops.add(top)
                items.extend(scan_remote(self.frame, self.sftp, e, top))
            self._items = [i for i in items if len(i[1]) <= MAX_REL]  # fixed-size field in Windows
            if skipped := len(items) - len(self._items):
                self.failed(f"{skipped} items were skipped because their folder paths are too long for Windows.")
        return self._items

    def failed(self, e):
        if self.error is None:
            self.error = str(e) or type(e).__name__
            self.on_error(self.error)

    def _descriptor(self):
        size = 4 + C.sizeof(FILEDESCRIPTOR) * len(self.items)
        handle = kernel32.GlobalAlloc(0x42, size)
        address = kernel32.GlobalLock(handle)
        _D.from_address(address).value = len(self.items)
        rows = (FILEDESCRIPTOR * len(self.items)).from_address(address + 4)
        for row, (e, rel) in zip(rows, self.items):
            row.flags = 0x80000000 | 0x4000 | 0x20 | 0x4 | (0 if e.is_dir else 0x40)
            row.attributes = 0x10 if e.is_dir else 0x80
            ticks = int(e.mtime * 10_000_000) + 116444736000000000
            row.written = W.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
            row.size_high, row.size_low = e.size >> 32, e.size & 0xFFFFFFFF
            row.name = rel
        kernel32.GlobalUnlock(handle)
        return handle

    def query(self, fe):
        ok = (fe[0].cf == CF_DESCRIPTOR and fe[0].tymed & TYMED_HGLOBAL
              or fe[0].cf == CF_CONTENTS and fe[0].tymed & TYMED_ISTREAM)
        return S_OK if ok else DV_E_FORMATETC

    def get_data(self, fe, medium):
        if self.query(fe) != S_OK:
            return DV_E_FORMATETC
        if fe[0].cf == CF_DESCRIPTOR:
            medium[0] = STGMEDIUM(TYMED_HGLOBAL, self._descriptor(), None)
        elif 0 <= fe[0].index < len(self.items):
            medium[0] = STGMEDIUM(TYMED_ISTREAM, RemoteStream(self, self.items[fe[0].index][0]).pointer, None)
        else:
            return DV_E_FORMATETC

    def formats(self, direction, out):
        if direction != 1:
            return E_NOTIMPL
        both = (FORMATETC * 2)(FORMATETC(CF_DESCRIPTOR, None, 1, -1, TYMED_HGLOBAL),
                               FORMATETC(CF_CONTENTS, None, 1, -1, TYMED_ISTREAM))
        shell32.SHCreateStdEnumFmtEtc(2, both, out)

    def set_async(self, on):
        self._async = bool(on)

    def get_async(self, out):
        out[0] = -1 if self._async else 0

    def start(self, ctx):
        self._busy = True

    def in_operation(self, out):
        out[0] = -1 if self._busy else 0

    def end(self, result, ctx, effects):
        self._busy = False

    def released(self):
        if self._sftp is not None:
            try:
                self._sftp.close()
            except Exception:
                pass


class DropSource(ComObject):
    def __init__(self):
        super().__init__([((IID_IDropSource,), [((_L, _D), self.go_on), ((_D,), self.feedback)])])

    def go_on(self, escape, keys):
        if escape:
            return DRAGDROP_S_CANCEL
        return S_OK if keys & 3 else DRAGDROP_S_DROP

    def feedback(self, effect):
        return DRAGDROP_S_USEDEFAULTCURSORS


def drag(frame, entries, on_error):
    """Run a drag from the current mouse press. Copying may continue after this returns."""
    data, source, effect = RemoteFiles(frame, entries, on_error), DropSource(), _D()
    data.set_async(True)
    try:
        ole32.DoDragDrop(data.pointer, source.pointer, 1, C.byref(effect))
    finally:
        source._release()
        data._release()
