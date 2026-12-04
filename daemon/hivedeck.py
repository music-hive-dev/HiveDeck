#!/usr/bin/python3
"""HiveDeck daemon: button presses become MPRIS commands, and the board gets
the current track.

Uses the system Python, because the Playerctl bindings come from Fedora packages.
"""
import glob
import json
import math

import gi
import serial

gi.require_version("Playerctl", "2.0")
from gi.repository import Gio, GLib, Playerctl  # noqa: E402

import config  # noqa: E402
from cover import Cover  # noqa: E402
from textimage import render, render_pause, text_height  # noqa: E402

# /dev/hivedeck comes from system/70-hivedeck.rules. The second entry works without
# that rule; if02 is the board's data port (if00 is the console).
PORT_PATTERNS = ("/dev/hivedeck", "/dev/serial/by-id/usb-HiveDeck_HiveDeck_*-if02")
RECONNECT_SECONDS = 2
REFRESH_SECONDS = 1  # the time display counts in seconds
SEEK_SECONDS = 3  # per step; the board repeats 4 times a second while held
MAX_TEXT = 200  # characters per line of text


class Players:
    """Keeps track of MPRIS players; the last one that started playing is active."""

    def __init__(self, on_change):
        self.on_change = on_change  # called when the board should be updated
        self.filter = {"mode": "all", "names": []}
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

    def active(self):
        """The player to show and control, or None."""
        for player in self.manager.props.players:
            listed = player.props.player_name in self.filter["names"]
            if self.filter["mode"] == "all" or listed == (self.filter["mode"] == "only"):
                return player
        return None

    def track(self):
        """The active player's state."""
        player = self.active()
        if player is None:
            return None
        try:
            length = player.print_metadata_prop("mpris:length")  # microseconds
            track = {
                "title": (player.get_title() or "Unknown title")[:MAX_TEXT],
                "artist": (player.get_artist() or "")[:MAX_TEXT],
                "album": (player.get_album() or "")[:MAX_TEXT],
                "player": player.props.player_name,
                "status": player.props.playback_status.value_nick.lower(),
                "pos": 0,
                "len": int(length or 0) / 1e6,
                "art": player.print_metadata_prop("mpris:artUrl"),
            }
        except (GLib.Error, ValueError):
            return None
        try:
            track["pos"] = round(max(0, player.get_position()) / 1e6, 1)
        except GLib.Error:
            pass  # some players don't report a position
        return track

    def seek(self, player, seconds):
        if not player.props.can_seek:
            return
        length = int(player.print_metadata_prop("mpris:length") or 0) / 1e6
        position = player.get_position() / 1e6
        # Seeking past the end would skip to the next track: stop just before it
        if seconds > 0 and length and position + seconds > length - 1:
            return
        player.seek(int(max(seconds, -position) * 1e6))
        self.on_change()

    def change_volume(self, player, percent):
        """Change the player's own volume (not the system's) by percent.

        Lands on a multiple of the step, so 5% steps go 40, 45, 50...
        """
        if not percent:
            return
        size = abs(percent) / 100
        volume = player.props.volume
        steps = volume / size
        if percent > 0:
            target = (math.floor(steps + 1e-6) + 1) * size
            target = min(target, max(volume, 1))  # don't push it past 100%
        else:
            target = max(0, (math.ceil(steps - 1e-6) - 1) * size)
        player.set_volume(round(target, 4))
        print(f"volume {round(target * 100)}% -> {player.props.player_name}", flush=True)
        return target

    def command(self, cmd, message=None):
        """Run a button command. Returns the new volume (0..1) for "volume"."""
        player = self.active()
        if player is None:
            print(f"{cmd}: no player running", flush=True)
            return None
        actions = {
            "prev": player.previous,
            "playpause": player.play_pause,
            "next": player.next,
            "rewind": lambda: self.seek(player, -SEEK_SECONDS),
            "forward": lambda: self.seek(player, SEEK_SECONDS),
            "volume": lambda: self.change_volume(player, int((message or {}).get("step", 0))),
        }
        if cmd not in actions:
            print(f"Unknown command: {cmd!r}", flush=True)
            return None
        try:
            result = actions[cmd]()
            if cmd not in ("rewind", "forward", "volume"):  # too many to log
                print(f"{cmd} -> {player.props.player_name}", flush=True)
            return result
        except GLib.Error as error:
            print(f"{cmd} failed: {error.message}", flush=True)
            return None


def format_time(seconds, length=0):
    """The time, with as many digits as the track length: 0:01:23 of 1:02:03."""
    seconds = int(seconds)
    longest = max(seconds, int(length))
    if longest >= 3600:
        hours = f"{seconds // 3600:0{len(str(longest // 3600))}}"
        return f"{hours}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    minutes = f"{seconds // 60:0{len(str(longest // 60))}}"
    return f"{minutes}:{seconds % 60:02}"


def texts(track):
    """What each text element shows."""
    return {
        "title": track["title"],
        "artist": track["artist"],
        "album": track["album"],
        "player": track["player"],
        "pos": format_time(track["pos"], track["len"]),
        "len": format_time(track["len"]) if track["len"] else "",
        "state": "" if track["status"] == "playing" else "paused",
        "pause": track["status"] != "playing",  # a symbol, so on or off
    }


def make_layout(settings):
    """The settings as a layout message for the board."""
    items = []
    for name, item in settings["elements"].items():
        if not item["show"]:
            continue
        entry = {"id": name, "x": item["x"], "y": item["y"], "w": item["w"]}
        if name == "cover":
            entry.update(type="cover", h=item["w"])
        elif name == "volume":
            entry.update(type="volume", h=item["h"], th=text_height(item["size"]),
                         color=int(item["color"][1:], 16), back=int(item["back"][1:], 16),
                         box=int(item["box"][1:], 16), ms=item["ms"])
        elif name == "bar":
            entry.update(type="bar", h=item["h"], color=int(item["color"][1:], 16),
                         back=int(item["back"][1:], 16))
        else:
            entry.update(type="text", h=item["h"] if "h" in item else text_height(item["size"]),
                         color=int(item["color"][1:], 16),
                         scroll=name in config.SCROLLING)
        items.append(entry)
    return {"bg": int(settings["background"][1:], 16),
            "brightness": settings["brightness"] / 100,
            "speed": settings["scroll_speed"], "items": items}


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
        self.sent_layout = None
        self.sent_text = {}
        self.sent_cover = None

    def connect(self):
        if self.port is None:
            for path in [p for pattern in PORT_PATTERNS for p in glob.glob(pattern)]:
                try:
                    # exclusive: a second daemon must not read the same buttons
                    self.port = serial.Serial(
                        path, timeout=0, write_timeout=4, exclusive=True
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
        except (OSError, serial.SerialException) as error:
            print(f"Sending failed: {error}", flush=True)
            self.disconnect()

    def send_line(self, message):
        self.write((json.dumps(message, separators=(",", ":")) + "\n").encode())

    def send_image(self, name, width, height, pixels):
        """A JSON line, followed by exactly "len" raw bytes."""
        header = {"img": name, "w": width, "h": height, "len": len(pixels)}
        self.write((json.dumps(header) + "\n").encode() + pixels)

    def update(self, settings, track, cover):
        """Send what changed: the layout, images, and always the state."""
        if self.port is None:
            return
        # Compare the settings, as fonts are not part of the layout message
        if self.sent_layout != settings:
            self.forget()
            self.send_line({"layout": make_layout(settings)})
            self.sent_layout = settings
        if track is None:
            self.send_line({"status": "none"})
            return
        elements = settings["elements"]
        for name, text in texts(track).items():
            if elements[name]["show"] and self.sent_text.get(name) != text:
                if name == "pause":
                    picture = render_pause(elements[name], text)
                else:
                    picture = render(elements[name], text, name in config.SCROLLING,
                                     settings["cjk_font"])
                self.send_image(name, *picture)
                self.sent_text[name] = text
        if elements["cover"]["show"] and cover and self.sent_cover != cover:
            size = elements["cover"]["w"]
            self.send_image("cover", size, size, cover)
            self.sent_cover = cover
        self.send_line({"status": track["status"], "pos": track["pos"],
                        "len": track["len"], "cover": cover is not None})

    def show_volume(self, settings, percent):
        """Show the volume on the board: the text as an image, then the box."""
        item = settings["elements"]["volume"]
        if self.port is None or not item["show"]:
            return
        self.send_image("volume", *render(config.volume_style(item), f"{percent}%", False,
                                               settings["cjk_font"]))
        self.send_line({"volume": percent})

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
    settings = config.load()
    pending = False

    def update():
        """Update the board soon; several signals become one update."""
        nonlocal pending
        if not pending:
            pending = True
            GLib.timeout_add(50, send)

    def send():
        nonlocal pending
        pending = False
        track = players.track()
        if track:
            cover.set(track["art"], settings["elements"]["cover"]["w"])
        board.update(settings, track, cover.pixels)
        return False  # run once

    def refresh():
        update()
        return True  # keep the timer running

    def on_message(message):
        if message.get("cmd") == "hello":  # the board (re)started: send it all
            board.forget()
            update()
        elif "cmd" in message:
            volume = players.command(message["cmd"], message)
            if message["cmd"] == "volume" and volume is not None:
                board.show_volume(settings, round(volume * 100))
        elif "error" in message:
            print(f"Board: {message['error']}", flush=True)

    def on_config(*_):
        nonlocal settings
        new = config.load()
        if new != settings:
            settings = new
            players.filter = settings["players"]
            update()

    cover = Cover(on_change=update)
    players = Players(on_change=update)
    players.filter = settings["players"]
    board = Board(on_message, on_connect=update)
    # The settings app saves a new file; watch the folder to notice it
    config.PATH.parent.mkdir(parents=True, exist_ok=True)
    monitor = Gio.File.new_for_path(str(config.PATH.parent)).monitor_directory(
        Gio.FileMonitorFlags.WATCH_MOVES, None
    )
    monitor.connect("changed", on_config)
    GLib.timeout_add_seconds(REFRESH_SECONDS, refresh)
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        pass
    if board.port:
        board.port.close()


if __name__ == "__main__":
    main()
