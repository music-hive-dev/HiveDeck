# HiveDeck

A small USB desk controller for Linux. A bar-shaped screen shows the song that is
playing, with cover art and a progress bar, and three buttons control playback.
One USB-C cable carries both power and data.

HiveDeck works with any player that supports MPRIS ([MusicHive](https://github.com/music-hive-dev/MusicHive), Spotify, Firefox, Chrome, VLC,
Elisa, mpv, ...). It follows the player that started playing most recently. It was
built for Fedora with KDE Plasma on Wayland, but needs no desktop-specific features.

## Features

- Title, artist, album, cover art, a progress bar and times on a 284x76 color screen
- Text in any script (Latin, Cyrillic, CJK, ...), drawn on the PC with Pango, so the
  board needs no fonts
- Long titles scroll
- Buttons: previous, play/pause and next; holding previous or next seeks
- Volume of the player itself (not the system volume) with button combos
- A settings app for layout, fonts, colors, brightness, scroll speed and which
  players to follow, with presets; changes show up on the screen right away
- One installer that sets up the PC and flashes the board

## Buttons

| Action | What it does |
|---|---|
| Press prev / next | Previous / next track |
| Hold prev / next | Seek back / forward |
| Press play/pause | Play or pause (acts when you let go) |
| Hold play/pause + press prev / next | Volume down / up by 1% |
| Hold play/pause + hold prev / next | Volume down / up in 5% steps |

## Hardware

| Part | Notes |
|---|---|
| RP2040 board with the Raspberry Pi Pico pinout | A USB-C clone works fine |
| 2.25" ST7789 TFT, 76x284, SPI | Some listings also say "128x160"; that is wrong |
| 3 tactile buttons, 6x6 mm | |
| 100 ohm resistor | For the backlight |

### Wiring

Pin numbers are the physical pins of the standard Pico layout. If the labels on a clone
board differ, go by the GP numbers. Unplug USB before changing any wiring.

| Part | GPIO | Physical pin |
|---|---|---|
| Screen VCC | 3V3 (OUT) | 36 |
| Screen GND | GND | 23 |
| Screen SCL (SCK, CLK) | GP18 | 24 |
| Screen SDA (MOSI, DIN) | GP19 | 25 |
| Screen RES | GP20 | 26 |
| Screen BLK (through 100 ohm) | GP21 | 27 |
| Screen CS | GP17 | 22 |
| Screen DC | GP16 | 21 |
| Button prev | GP1 | 2 |
| Button play/pause | GP0 | 1 |
| Button next | GP2 | 4 |
| Buttons, shared ground | GND | 3 |

- Power the screen from 3V3, never from VBUS/5V.
- Each button has 4 legs. Use two that sit diagonally across from each other: one to
  its GPIO, the other to ground. The buttons need no resistors.

To check the wiring, copy `tools/hardware_test.py` to the board as `code.py`. It draws
the screen edges and prints button presses on the serial console.

## Install

1. Double-click **Install HiveDeck** and choose to run it if asked
   (or run `./install.py` in a terminal). Run it as your normal user, not with sudo.
2. Enter your password when asked, and plug in the board.

For a new board, hold its BOOTSEL button while plugging it in. The installer puts
CircuitPython 10 and the HiveDeck firmware on it. After that, just plug it in.

The installer sets up:

- Fedora packages: `playerctl`, `python3-gobject`, `python3-cairo`, `python3-pillow`,
  `python3-pyserial`, `pango`, `python3-pyside6` and fonts
- A udev rule that gives the board a stable name, `/dev/hivedeck`
- The daemon as a systemd user service, so it starts when you log in
- **HiveDeck Settings** and **Uninstall HiveDeck** in the application menu
- The firmware on the board

Run the installer again to update. `./install.py --board` updates only the board.

The installer uses `dnf`, so it is Fedora-only. On other distributions, install the
matching packages yourself; the rest is plain Python.

### Settings

Open **HiveDeck Settings** from the application menu to move, resize, show or hide
every element, and to change fonts, colors, brightness and scroll speed. The **CJK
font** on the Screen tab is used for characters the element's own font lacks; HiveDeck
installs Pretendard JP for that. It can also
follow only some players, or ignore some. Every change is saved and shown at once.
Settings are stored in `~/.config/hivedeck/`.

### Uninstall

Start **Uninstall HiveDeck** from the application menu or this folder (or run
`./install.py --uninstall`). It removes HiveDeck from the PC and, if you want, from the
board, and asks before deleting your settings. Fedora packages stay installed.

## How it works

```
 PC                                           Board (CircuitPython)
 ┌───────────────────────────┐  USB serial    ┌────────────────────────┐
 │ MPRIS players             │  JSON lines    │ buttons (keypad)       │
 │   ↕ playerctl             │ ◄────────────  │ {"cmd": "next"}        │
 │ daemon/hivedeck.py        │                │                        │
 │   Pango → text images     │ ────────────►  │ displayio → ST7789     │
 │   Pillow → cover (RGB565) │  layout,       │                        │
 └───────────────────────────┘  state, images └────────────────────────┘
```

- **`firmware/`** runs on the board. `boot.py` opens a second USB serial port for data,
  names the device "HiveDeck" and hides the CIRCUITPY drive. `code.py` reads the
  buttons and draws what the PC sends. `lib/` holds the Adafruit libraries it needs.
- **`daemon/`** runs on the PC. `hivedeck.py` follows the MPRIS players through
  playerctl, turns button presses into commands, and sends the layout, the state and
  images to the board. `textimage.py` draws text, `cover.py` loads cover art,
  `settings.py` is the settings app.
- **`system/`** holds the udev rule, the systemd service and the menu entries.

The protocol is newline-delimited JSON. The board sends commands such as
`{"cmd":"playpause"}` or `{"cmd":"volume","step":5}`. The PC sends the layout, the
player state, and images: a JSON header followed by the raw pixels.

### Working on the board

The CIRCUITPY drive is hidden. To see it, hold play/pause while plugging in the board.
The serial console is the first port (`tio /dev/ttyACM0`, your user must be in the
`dialout` group).

## License

HiveDeck is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either
version 3 of the License, or (at your option) any later version. See [LICENSE](LICENSE).

The Adafruit libraries in `firmware/lib` are MIT-licensed; see
[`firmware/lib/README.md`](firmware/lib/README.md).

The Pretendard JP fonts in `fonts/` (used for Japanese and Korean text) are by Kil
Hyung-jin and licensed under the SIL Open Font License 1.1; see
[`fonts/PretendardJP.LICENSE.txt`](fonts/PretendardJP.LICENSE.txt).
