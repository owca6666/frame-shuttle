"""Build dist/FrameShuttle-<version>-windows.zip: the program plus every license it must ship with."""
import hashlib
import importlib.metadata as metadata
import re
import shutil
import sys
import zipfile
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from frameshuttle import __version__  # noqa: E402

DIST = ROOT / "dist"
PACKAGE = ROOT / "frameshuttle"


def licenses(folder):
    """Copy the license files of each bundled library, and Python's own."""
    summary = ["Frame Shuttle includes these libraries, unmodified:\n"]
    lines = (ROOT / "requirements.txt").read_text("utf-8").splitlines()
    for name in [re.split("==", line)[0] for line in lines if line.strip()]:
        dist = metadata.distribution(name)
        texts = [f for f in dist.files or [] if re.search(r"licen[sc]e|copying|notice", f.name, re.I)
                 and f.suffix.lower() not in (".py", ".pyc")
                 and "Commercial" not in f.name]  # Qt is used under the LGPL, see tools/licenses
        target = folder / name
        target.mkdir(parents=True)
        for f in texts:
            shutil.copy(dist.locate_file(f), target / f.name)
        license_ = dist.metadata.get("License-Expression") or dist.metadata.get("License") or "see its folder"
        summary.append(f"{name} {dist.version}: {license_.splitlines()[0]} - https://pypi.org/project/{name}/")
        if not texts:  # Qt: covered by tools/licenses
            target.rmdir()
    python = Path(sys.base_prefix) / "LICENSE.txt"
    shutil.copy(python, folder / "Python-LICENSE.txt")
    for extra in (ROOT / "tools/licenses").glob("*.txt"):
        shutil.copy(extra, folder)
    summary.append("\nThe LGPL libraries can be replaced: change requirements.txt in the source code and run "
                   "tools/build.py.\nTheir source code is at the links above; Qt's is at https://code.qt.io/.")
    (folder / "README.txt").write_text("\n".join(summary), "utf-8")


def main():
    shutil.rmtree(DIST, ignore_errors=True)
    PyInstaller.__main__.run([
        "--noconfirm", "--log-level", "ERROR", "--onefile", "--windowed", "--name", "FrameShuttle",
        "--icon", str(PACKAGE / "icon.ico"), "--add-data", f"{PACKAGE / 'icon.png'};frameshuttle",
        "--collect-submodules", "zeroconf", "--paths", str(ROOT), "--distpath", str(DIST),
        "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"), str(ROOT / "main.py")])
    folder = DIST / "licenses"
    folder.mkdir()
    licenses(folder)
    shutil.copy(ROOT / "LICENSE", DIST / "LICENSE.txt")
    archive = DIST / f"FrameShuttle-{__version__}-windows.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(DIST / "FrameShuttle.exe", "FrameShuttle.exe")
        z.write(DIST / "LICENSE.txt", "LICENSE.txt")
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(DIST))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (DIST / "SHA256SUMS.txt").write_text(f"{digest}  {archive.name}\n", "utf-8", newline="\n")
    print(archive.name, digest)


if __name__ == "__main__":
    main()
