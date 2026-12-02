#!/usr/bin/python3
"""HiveDeck daemon: button presses become MPRIS commands, and the board gets
the current track.

Uses the system Python, because the Playerctl bindings come from Fedora packages.
"""
import glob
import json

import gi
import serial

gi.require_version("Playerctl", "2.0")
from gi.repository import GLib, Playerctl  # noqa: E402

from cover import SIZE, Cover  # noqa: E402
from textimage import render  # noqa: E402

# /dev/hivedeck comes from system/70-hivedeck.rules. The second entry works without
# that rule; if02 is the board's data port (if00 is the console).
PORT_PATTERNS = ("/dev/hivedeck", "/dev/serial/by-id/usb-Raspberry_Pi_Pico_*-if02")
RECONNECT_SECONDS = 2
RESYNC_SECONDS = 2  # resend the position, in case the player jumped
MAX_TEXT = 200  # characters per line of text


class Players:
    """Keeps track of MPRIS players; the last one that started playing is active."""

    def __init__(self, on_change):
        self.on_change = on_change  # called when the board should be updated
        self.manager = Playerctl.PlayerManager()
        self.manager.connect("name-appeared", lambda _m, name: self.add(name))
        self.manager.connect("player-vanished", lambda *_: self.on_change())
        for name in self.manager.props.player_names:
            self.add(name)

    def add(self, name):
        try:
            player = Playerctl.Player.new_from_name(name)
            # manage_player also removes the player again when it quits
            self.manager.manage_player(player)
            player.connect("playback-status::playing", self.on_playing)
            for signal in ("playback-status", "metadata", "seeked"):
                player.connect(signal, lambda *_: self.on_change())
            if player.props.playback_status == Playerctl.PlaybackStatus.PLAYING:
                self.manager.move_player_to_top(player)
            self.on_change()
        except GLib.Error as error:
            print(f"Could not add player {name.name}: {error.message}", flush=True)

    def on_playing(self, player, _status):
        self.manager.move_player_to_top(player)

    def track(self):
        """The active player's state as a message for the board."""
        idle = {"title": "", "artist": "", "status": "none", "pos": 0, "len": 0,
                "art": None}
        players = self.manager.props.players
        if not players:
            return idle
        player = players[0]
        try:
            length = player.print_metadata_prop("mpris:length")  # microseconds
            message = {
                "title": (player.get_title() or "Unknown title")[:MAX_TEXT],
                "artist": (player.get_artist() or "")[:MAX_TEXT],
                "status": player.props.playback_status.value_nick.lower(),
                "pos": 0,
                "len": int(length or 0) / 1e6,
                "art": player.print_metadata_prop("mpris:artUrl"),
            }
        except (GLib.Error, ValueError):
            return idle
        try:
            message["pos"] = round(max(0, player.get_position()) / 1e6, 1)
        except GLib.Error:
            pass  # some players don't report a position
        return message

    def command(self, cmd):
        players = self.manager.props.players
        if not players:
            print(f"{cmd}: no player running", flush=True)
            return
        player = players[0]
        actions = {
            "prev": player.previous,
            "playpause": player.play_pause,
            "next": player.next,
        }
        if cmd not in actions:
            print(f"Unknown command: {cmd!r}", flush=True)
            return
        try:
            actions[cmd]()
            print(f"{cmd} -> {player.props.player_name}", flush=True)
        except GLib.Error as error:
            print(f"{cmd} failed: {error.message}", flush=True)


class Board:
    """Serial link to the board; reconnects by itself after an unplug."""

    def __init__(self, on_message, on_connect):
        self.on_message = on_message
        self.on_connect = on_connect
        self.port = None
        self.watch = None
        self.forget()
        self.buffer = b""
        self.last_error = None
        self.connect()
        GLib.timeout_add_seconds(RECONNECT_SECONDS, self.connect)

    def forget(self):
        """The board has lost its images: send them again next time."""
        self.sent_text = {}
        self.sent_cover = None

    def connect(self):
        if self.port is None:
            for path in [p for pattern in PORT_PATTERNS for p in glob.glob(pattern)]:
                try:
                    # exclusive: a second daemon must not read the same buttons
                    self.port = serial.Serial(
                        path, timeout=0, write_timeout=1, exclusive=True
                    )
                except (OSError, serial.SerialException) as error:
                    if str(error) != self.last_error:  # don't repeat every 2 s
                        print(f"Cannot open board: {error}", flush=True)
                        self.last_error = str(error)
                    continue
                self.buffer = b""
                self.forget()
                self.last_error = None
                self.watch = GLib.io_add_watch(
                    self.port.fileno(),
                    GLib.PRIORITY_DEFAULT,
                    GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                    self.on_readable,
                )
                print(f"Board connected: {path}", flush=True)
                self.on_connect()
                break
        return True  # keep the timer running

    def disconnect(self):
        print("Board disconnected", flush=True)
        GLib.source_remove(self.watch)
        self.port.close()
        self.port = None

    def write(self, data):
        if self.port is None:
            return
        try:
            self.port.write(data)
        except (OSError, serial.SerialException):
            self.disconnect()

    def send_image(self, name, width, height, pixels):
        """A JSON line, followed by exactly "len" raw bytes."""
        header = {"img": name, "w": width, "h": height, "len": len(pixels)}
        self.write((json.dumps(header) + "\n").encode() + pixels)

    def send_track(self, track, cover):
        """Send the images that changed, then the state."""
        if track["status"] != "none":
            for name in ("title", "artist"):
                if self.sent_text.get(name) != track[name]:
                    self.send_image(name, *render(name, track[name]))
                    self.sent_text[name] = track[name]
            if cover and self.sent_cover != cover:
                self.send_image("cover", SIZE, SIZE, cover)
                self.sent_cover = cover
        state = {key: track[key] for key in ("status", "pos", "len")}
        state["cover"] = cover is not None  # show the cover or the gray square
        self.write((json.dumps(state) + "\n").encode())

    def on_readable(self, _fd, condition):
        try:
            if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
                raise OSError("port closed")
            chunk = self.port.read(1024)
            if not chunk:
                raise OSError("no data")
        except (OSError, serial.SerialException):
            self.disconnect()
            return False  # disconnect() already removed this watch
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except ValueError:
                print(f"Ignoring bad line: {line!r}", flush=True)
                continue
            if isinstance(message, dict):
                self.on_message(message)
        return True


def main():
    pending = False

    def update():
        """Send the current track soon; several signals become one message."""
        nonlocal pending
        if not pending:
            pending = True
            GLib.timeout_add(50, send_track)

    def send_track():
        nonlocal pending
        pending = False
        track = players.track()
        cover.set_url(track["art"])
        board.send_track(track, cover.pixels)
        return False  # run once

    def resync():
        update()
        return True  # keep the timer running

    def on_message(message):
        if message.get("cmd") == "hello":  # the board (re)started: send it all
            board.forget()
            update()
        elif "cmd" in message:
            players.command(message["cmd"])

    cover = Cover(on_change=update)
    players = Players(on_change=update)
    board = Board(on_message, on_connect=update)
    GLib.timeout_add_seconds(RESYNC_SECONDS, resync)
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        pass
    if board.port:
        board.port.close()


if __name__ == "__main__":
    main()
