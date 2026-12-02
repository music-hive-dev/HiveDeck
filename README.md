# HiveDeck

A small USB desk controller for Fedora: shows the current track and cover art, and
controls playback with three buttons. Wiring is described in `CLAUDE.md`.

## Install

1. Double-click **Install HiveDeck** and choose to run it if asked.
   (Or run `./install.py` in a terminal.)
2. Enter your password when asked, and plug in the board.

For a new board, hold its BOOTSEL button while plugging it in. The installer puts
CircuitPython and the HiveDeck firmware on it. After that, just plug it in.

Change fonts, colors, layout and players in **HiveDeck Settings** (application menu).

Run the installer again to update.

## Uninstall

Start **Uninstall HiveDeck** from the application menu or this folder (or run
`./install.py --uninstall`). It removes HiveDeck from the PC and, if you want, from the
board, and asks before deleting your settings. Fedora packages stay installed.
