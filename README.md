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
- **Get new screenshots** copies the screenshots and recordings you haven't copied before into
  `Pictures\Steam Frame` (change it under Options). It looks in Steam's screenshots and the usual capture
  folders; right-click any other folder to include it. Steam's background recordings must be exported
  in Steam first.
- If the headset sleeps or Wi-Fi drops, remembered headsets reconnect by themselves and transfers carry on
  where they stopped, as long as the app stays open. (Files dragged out to Explorer are copied by Windows,
  so those start again. **Save to PC** can resume.)
- **Transfers** shows what's queued. Reorder it, or retry anything that failed.
- Ctrl+V sends copied files or a copied picture to the open folder. Ctrl+F searches the folder.
- Right-click a folder to pin it to the sidebar. Right-click files for rename and delete.
- Options has image previews, hidden files, and **Add to Explorer's “Send to” menu**. With that on, right-click
  files in Explorer and choose Send to › Steam Frame (on Windows 11, under *Show more options*). They go to
  the headset's Downloads folder.

Copying an APK or a game over doesn't install it.

## Privacy and security

- Files go directly between your PC and headset over SFTP (SSH). There is no account, cloud or telemetry.
- **Tell me about new versions** is off by default. If you turn it on, the app asks GitHub for the latest
  version number each time it starts. Nothing else contacts the internet.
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
