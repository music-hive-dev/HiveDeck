"""HiveDeck firmware: shows the current track and sends button presses to the PC.

Both directions use newline-delimited JSON on the USB data port. The PC draws the
text, so every script works: an image is a JSON line followed by raw pixels.
"""
import json
import time

import bitmaptools
import board
import busio
import displayio
import keypad
import terminalio
import usb_cdc
from adafruit_display_text import bitmap_label
from adafruit_st7789 import ST7789
from fourwire import FourWire

WIDTH = 284
HEIGHT = 76
COVER = 76  # cover art is 76x76 on the left
TEXT_X = 84
TEXT_W = WIDTH - TEXT_X - 4
IMAGE_W = 1200  # widest text image; keep in step with daemon/textimage.py

SCROLL_STEP = 2  # pixels per step
SCROLL_MS = 50  # time per step
SCROLL_PAUSE_MS = 2000  # wait at both ends

# --- Screen (settings confirmed with tools/hardware_test.py) ---
displayio.release_displays()  # free the pins after a soft reload
spi = busio.SPI(clock=board.GP18, MOSI=board.GP19)
bus = FourWire(
    spi,
    command=board.GP16,
    chip_select=board.GP17,
    reset=board.GP20,
    baudrate=24_000_000,
)
display = ST7789(
    bus,
    width=WIDTH,
    height=HEIGHT,
    rotation=90,
    colstart=82,
    rowstart=18,
    backlight_pin=board.GP21,
    backlight_on_high=False,  # this module lights up when BLK is low
)
bus.send(0x20, b"")  # INVOFF: this panel needs color inversion off

def now_ms():
    return time.monotonic_ns() // 1_000_000


class ScrollingText:
    """One line of text, received as an image; scrolls if it is too wide."""

    def __init__(self, color, y, height):
        # 4 gray levels, 2 bits per pixel
        self.palette = displayio.Palette(4)
        for level in range(4):
            part = 0
            for shift in (16, 8, 0):
                part |= ((color >> shift & 0xFF) * level // 3) << shift
            self.palette[level] = part
        self.height = height
        self.bitmap = displayio.Bitmap(IMAGE_W, height, 4)
        self.grid = displayio.TileGrid(
            self.bitmap, pixel_shader=self.palette, x=TEXT_X, y=y
        )
        self.overflow = 0
        self.offset = 0
        self.next_ms = 0

    def set_image(self, width, pixels):
        """pixels: rows of packed 2-bit pixels, each row padded to a full byte."""
        self.bitmap.fill(0)
        target = memoryview(self.bitmap)
        stride = len(target) // self.height
        row = (width + 3) // 4
        for y in range(self.height):
            target[y * stride : y * stride + row] = pixels[y * row : (y + 1) * row]
        self.bitmap.dirty()
        self.overflow = max(0, width - TEXT_W)
        self.offset = 0
        self.grid.x = TEXT_X
        self.next_ms = now_ms() + SCROLL_PAUSE_MS

    def update(self, now):
        if not self.overflow or now < self.next_ms:
            return
        if self.offset >= self.overflow:
            self.offset = 0  # jump back to the start
        else:
            self.offset = min(self.offset + SCROLL_STEP, self.overflow)
        self.grid.x = TEXT_X - self.offset
        at_end = self.offset in (0, self.overflow)
        self.next_ms = now + (SCROLL_PAUSE_MS if at_end else SCROLL_MS)


# --- Layout ---
title = ScrollingText(0xFFFFFF, 0, 28)
artist = ScrollingText(0xB0B0B0, 28, 22)
LINES = {"title": title, "artist": artist}

bar_palette = displayio.Palette(2)
bar_palette[0] = 0x303030
bar_palette[1] = 0xFFB000
bar_bitmap = displayio.Bitmap(TEXT_W, 4, 2)
bar = displayio.TileGrid(bar_bitmap, pixel_shader=bar_palette, x=TEXT_X, y=53)


def small_label(anchor_x, x):
    item = bitmap_label.Label(terminalio.FONT, text=" ", color=0x909090)
    item.anchor_point = (anchor_x, 0.5)
    item.anchored_position = (x, 67)
    return item


pos_label = small_label(0, TEXT_X)
state_label = small_label(0.5, TEXT_X + TEXT_W // 2)
len_label = small_label(1, TEXT_X + TEXT_W)

# Shown instead of title and artist when there is no track
idle_label = bitmap_label.Label(terminalio.FONT, text=" ", color=0xFFFFFF)
idle_label.anchor_point = (0, 0.5)
idle_label.anchored_position = (TEXT_X, 26)

# Opaque block on the left: gray square plus a black gap. It is drawn after the
# text, so scrolling text disappears behind it.
block_palette = displayio.Palette(2)
block_palette[0] = 0x000000
block_palette[1] = 0x202020
block_bitmap = displayio.Bitmap(TEXT_X, HEIGHT, 2)
bitmaptools.fill_region(block_bitmap, 0, 0, COVER, COVER, 1)
block = displayio.TileGrid(block_bitmap, pixel_shader=block_palette)

# Cover art on top of the gray square, hidden while there is none
cover_bitmap = displayio.Bitmap(COVER, COVER, 65535)
cover = displayio.TileGrid(
    cover_bitmap,
    pixel_shader=displayio.ColorConverter(
        input_colorspace=displayio.Colorspace.RGB565
    ),
)
cover.hidden = True

group = displayio.Group()
for item in (
    title.grid, artist.grid, idle_label, bar, pos_label, state_label, len_label,
    block, cover,
):
    group.append(item)
display.root_group = group

# --- Player state (position is counted on the board between messages) ---
status = "none"
position_ms = 0
length_ms = 0
received_ms = 0
shown_bar = -1


def set_text(item, text):
    if item.text != text:
        item.text = text


def format_time(ms):
    seconds = ms // 1000
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    return f"{seconds // 60}:{seconds % 60:02}"


def show_idle(text):
    global status, length_ms, position_ms
    status = "none"
    length_ms = position_ms = 0
    title.grid.hidden = artist.grid.hidden = cover.hidden = True
    set_text(idle_label, text)


def show_state(message):
    global status, position_ms, length_ms, received_ms
    status = message["status"]
    if status == "none":
        show_idle("Nothing playing")
        return
    position_ms = int((message.get("pos") or 0) * 1000)
    length_ms = int((message.get("len") or 0) * 1000)
    received_ms = now_ms()
    set_text(idle_label, " ")
    title.grid.hidden = artist.grid.hidden = False
    cover.hidden = not message.get("cover")


def update_progress(now):
    global shown_bar
    pos = position_ms
    if status == "playing":
        pos += now - received_ms
    if length_ms:
        pos = min(pos, length_ms)
    filled = TEXT_W * pos // length_ms if length_ms else 0
    if filled != shown_bar:
        bitmaptools.fill_region(bar_bitmap, 0, 0, TEXT_W, 4, 0)
        if filled:
            bitmaptools.fill_region(bar_bitmap, 0, 0, filled, 4, 1)
        shown_bar = filled
    idle = status == "none"
    set_text(pos_label, " " if idle else format_time(pos))
    set_text(len_label, format_time(length_ms) if length_ms else " ")
    set_text(state_label, "paused" if status in ("paused", "stopped") else " ")


# --- Buttons (active low, internal pull-ups, debounced by keypad) ---
COMMANDS = ("prev", "playpause", "next")
keys = keypad.Keys(
    (board.GP1, board.GP0, board.GP2), value_when_pressed=False, pull=True
)

# --- Serial link to the PC (None if boot.py has not run yet) ---
data = usb_cdc.data
if data is None:
    print("No data port: is boot.py on the board? Replug USB after copying it")
else:
    data.timeout = 0
    data.write_timeout = 0.1  # never hang if the PC stops reading
buffer = b""
image = None  # header of the image being received
received = 0  # bytes of it so far
image_ms = 0  # when its last bytes arrived
COVER_BYTES = COVER * COVER * 2  # RGB565
scratch = bytearray(COVER_BYTES)  # room for the largest image
scratch_view = memoryview(scratch)


def send(message):
    """Send one JSON line. Returns False if nobody has the data port open."""
    if data is None or not data.connected:
        return False
    line = (json.dumps(message) + "\n").encode()
    return data.write(line) == len(line)


def start_image(header):
    """Check an image header and get ready for the pixels after it."""
    global image, received, image_ms
    name = header["img"]
    width = header.get("w", 0)
    expected = None  # size this image must have
    if name == "cover":
        expected = COVER_BYTES
    elif name in LINES and 0 < width <= IMAGE_W:
        expected = (width + 3) // 4 * LINES[name].height
    if expected is None or header.get("len") != expected:
        print("Ignoring bad image")
        return
    image = header
    received = 0
    image_ms = now_ms()


def add_pixels(chunk):
    """Store image bytes; returns what is left over after the image."""
    global received
    count = min(len(chunk), image["len"] - received)
    scratch_view[received : received + count] = chunk[:count]
    received += count
    finish_image()
    return chunk[count:]


def finish_image():
    global image
    if received == image["len"]:
        if image["img"] == "cover":
            bitmaptools.arrayblit(cover_bitmap, scratch_view.cast("H"))
        else:
            LINES[image["img"]].set_image(image["w"], scratch_view)
        image = None


def handle_line(line):
    try:
        message = json.loads(line)
    except ValueError:
        print("Ignoring bad line")
        return
    if not isinstance(message, dict):
        return
    if "img" in message:
        start_image(message)
    elif "status" in message:
        show_state(message)


def receive():
    """Read what has arrived and handle every complete line or image."""
    global buffer, image, received, image_ms
    if data is None:
        return
    while data.in_waiting:
        if image:
            count = min(data.in_waiting, image["len"] - received)
            received += data.readinto(scratch_view[received : received + count])
            image_ms = now_ms()
            finish_image()
            continue
        buffer += data.read(data.in_waiting)
        while not image and b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            handle_line(line)
            if image:
                buffer = add_pixels(buffer)  # pixels that came with the header
        if len(buffer) > 4096:
            buffer = b""  # garbage without a newline
    if image and now_ms() - image_ms > 2000:
        print("Image incomplete")
        image = None


show_idle("Waiting for PC")
print("HiveDeck ready")
was_connected = False
while True:
    now = now_ms()
    event = keys.events.get()
    if event and event.pressed:
        cmd = COMMANDS[event.key_number]
        print(cmd, "sent" if send({"cmd": cmd}) else "(PC not listening)")

    connected = data is not None and data.connected
    if was_connected and not connected:
        buffer = b""
        image = None
        show_idle("Waiting for PC")
    if connected and not was_connected:
        send({"cmd": "hello"})  # ask the PC for the current track
    was_connected = connected

    receive()
    now = now_ms()
    title.update(now)
    artist.update(now)
    update_progress(now)
    time.sleep(0.005)
