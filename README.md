# Frame Shuttle

Drag files between a Windows PC and a Steam Frame, over your own network. Nothing is installed on the headset.

![Frame Shuttle showing the files on a headset](docs/screenshot.png)

> **Early release.** It has been confirmed working on a real Steam Frame, but not yet on many setups.
> If something doesn't work, please open an issue with the message you see.

## Install

Download the zip from this repository's **Releases** page, extract it, and run `FrameShuttle.exe`.
It needs 64-bit Windows 10 or 11. The program isn't code-signed, so Windows may warn about an unknown
publisher; you can compare the download with `SHA256SUMS.txt`, or build it yourself (see below).

## Set up the headset (once)

1. Steam Settings › System › turn on **Enable Developer Mode**.
2. Developer › **Set User Password**.

Developer Mode opens remote access to the headset on your network. Use a strong password, and turn
Developer Mode off when you don't need it.

## Use it

Enter that password and connect. The default name `frame` usually works; otherwise use **Find headsets**
or the IP address from Steam Settings › Internet. The headset must be awake and on the same network.

- Drop files or folders on the list to send them. Drop on a folder to send into it.
- Drag files out to the desktop or any Explorer folder to copy them to the PC.
- Right-click for rename, delete and hidden files.

Copying an APK or a game over doesn't install it.

## Privacy and security

- Files go directly between your PC and headset over SFTP (SSH). There is no account, cloud or telemetry.
- Your password is never saved. "Remember this PC" adds this app's key to `~/.ssh/authorized_keys` on the
  headset (the line ending `frame-shuttle`; delete it to revoke). The private key stays in
  `%APPDATA%\FrameShuttle`.
- The headset's identity is remembered on first connection, and you are warned if it changes.

## Develop

Needs Python 3.13 on Windows.

```powershell
pip install -r requirements-dev.txt
python main.py
python -m pytest
python tools/build.py
```

To release: update `__version__` in `frameshuttle/__init__.py` and `CHANGELOG.md`, then push a matching tag
such as `v0.1.0`. GitHub Actions tests and builds it, then leaves a draft release for you to publish.

## License

[MIT](LICENSE). The download also contains Qt, Paramiko, zeroconf and other libraries under their own
licenses, included in its `licenses` folder.

Frame Shuttle is an independent project, not affiliated with or endorsed by Valve. Steam and Steam Frame
are trademarks of Valve Corporation.
