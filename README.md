<p align="center"><img src="assets/icon.png" width="128" alt="Black Hole icon"></p>

# Black Hole

A live ASCII-art black hole. Every frame is drawn out of tiny glyphs, with a glowing,
gravitationally lensed accretion disk you can fly the camera around, at up to 120 fps.

![Black Hole running](assets/screenshot.png)

## Install (Windows)

Press **Win + R**, type `powershell`, press Enter, then paste this and press Enter:

```powershell
irm https://raw.githubusercontent.com/sorrowcom/blackhole-ascii/main/install.ps1 | iex
```

It works on any Windows 10 or 11 PC, needs no admin, and takes about a minute. It puts **Black Hole** on your
desktop and in the Start menu and starts it. If the PC has no Python, it installs the official one from python.org
just for this app. Run the same line again to update. To uninstall, delete the folder `%LOCALAPPDATA%\BlackHole`
and the two shortcuts (and, if it installed Python 3.13, remove that under Settings → Apps).

### Or: the single exe

**[⬇ Download BlackHole.exe](https://github.com/sorrowcom/blackhole-ascii/releases/latest/download/BlackHole.exe)**: one file, nothing to install.
It isn't code-signed, so some PCs block it: *"Windows protected your PC"* (click **More info → Run anyway**), or
Smart App Control and some antivirus programs refuse to open it at all ("you may not have the appropriate permissions").
If that happens, use the install line above instead.

All versions are on the [Releases page](https://github.com/sorrowcom/blackhole-ascii/releases).

## Controls

| Input | Action |
| --- | --- |
| Drag | Turn the camera around the hole (flick it to keep it spinning) |
| Mouse wheel, `+` / `-` | Zoom |
| Double-click, `C` | Re-centre |
| Arrow keys | Turn |
| `F` / `F11` | Fullscreen |
| `R` | Replay the intro |
| `Space` | Skip the intro |
| `Esc` | Leave fullscreen, or close (plays the outro; close again to quit at once) |

## Run from source (Windows, macOS, Linux)

You need Python 3 with tkinter (included in the standard Windows and macOS installers).

```
pip install -r requirements.txt
python blackhole.py
```

On Linux, if tkinter is missing, install it with your package manager (for example `sudo apt install python3-tk`).

`python blackhole.py --bench [outdir]` renders the intro, a camera turn and the outro without a
window, prints timings, and saves the frames to `outdir` if given.

## Build the exe yourself

```
pip install -r requirements.txt pyinstaller
powershell -ExecutionPolicy Bypass -File build.ps1
```

This writes `dist\BlackHole.exe`. The icon is rendered by the app's own renderer: `python tools/make_icon.py`
regenerates `assets/icon.ico` and `assets/icon.png`.
