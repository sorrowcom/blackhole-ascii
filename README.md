# blackhole-ascii

A live ASCII-art black hole in Python. Every frame is drawn out of tiny glyphs, with a glowing,
gravitationally lensed accretion disk you can fly the camera around.

## Run it

You need Python 3 with tkinter (included in the standard Windows and macOS installers).

```
pip install -r requirements.txt
python blackhole.py
```

On Linux, if tkinter is missing, install it with your package manager (for example `sudo apt install python3-tk`).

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

## Headless benchmark

```
python blackhole.py --bench [outdir]
```

Renders the intro, a camera turn and the outro without a window, prints timings, and saves the
frames to `outdir` if given.
