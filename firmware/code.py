"""HiveDeck firmware: shows what the PC sends, and reports button presses.

Both directions use newline-delimited JSON on the USB data port. The PC decides the
layout and draws all text; an image is a JSON line followed by raw pixels.
"""
import gc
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
MAX_WIDTH = 1200  # keep these in step with daemon/textimage.py
MAX_BYTES = 8400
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


def blend(back, color, level):
    """Color between back (level 0) and color (level 3)."""
    result = 0
    for shift in (16, 8, 0):
        a = back >> shift & 0xFF
        b = color >> shift & 0xFF
        result |= (a + (b - a) * level // 3) << shift
    return result


# --- Elements on the screen ---
class Element:
    """Something at a position; keeps its bitmap while its size stays the same."""

    def __init__(self, spec):
        self.w = spec["w"]
        self.h = spec["h"]
        self.scroll = spec.get("scroll", False)

    def fits(self, spec):
        return (self.w, self.h, self.scroll) == (
            spec["w"], spec["h"], spec.get("scroll", False)
        )

    def place(self, spec, bg):
        self.grid.x = spec["x"]
        self.grid.y = spec["y"]

    def update(self, now):
        pass


class Text(Element):
    """One line of text, received as an image; may scroll if it is too wide."""

    def __init__(self, spec):
        super().__init__(spec)
        self.palette = displayio.Palette(4)  # 4 levels, 2 bits per pixel
        self.palette.make_transparent(0)
        self.bitmap = displayio.Bitmap(self.w, self.h, 4)
        self.source = self.bitmap
        if self.scroll:
            width = max(self.w, min(MAX_WIDTH, MAX_BYTES // self.h * 4))
            self.source = displayio.Bitmap(width, self.h, 4)
        self.grid = displayio.TileGrid(self.bitmap, pixel_shader=self.palette)
        self.overflow = 0
        self.offset = 0
        self.next_ms = 0

    def place(self, spec, bg):
        super().place(spec, bg)
        for level in range(1, 4):
            self.palette[level] = blend(bg, spec["color"], level)

    def size_of(self, width):
        """Bytes of an image this wide, or None if it doesn't fit."""
        if 0 < width <= self.source.width:
            return (width + 3) // 4 * self.h
        return None

    def set_image(self, width, pixels):
        self.source.fill(0)
        target = memoryview(self.source)
        stride = len(target) // self.h
        row = (width + 3) // 4
        for y in range(self.h):
            target[y * stride : y * stride + row] = pixels[y * row : (y + 1) * row]
        self.source.dirty()
        self.overflow = max(0, width - self.w)
        self.offset = 0
        self.next_ms = now_ms() + SCROLL_PAUSE_MS
        self.draw()

    def draw(self):
        if self.scroll:
            bitmaptools.blit(
                self.bitmap, self.source, 0, 0,
                x1=self.offset, y1=0, x2=self.offset + self.w, y2=self.h,
            )

    def update(self, now):
        if not self.overflow or now < self.next_ms:
            return
        if self.offset >= self.overflow:
            self.offset = 0  # jump back to the start
        else:
            self.offset = min(self.offset + scroll_step, self.overflow)
        self.draw()
        at_end = self.offset in (0, self.overflow)
        self.next_ms = now + (SCROLL_PAUSE_MS if at_end else SCROLL_MS)


class Cover(Element):
    def __init__(self, spec):
        super().__init__(spec)
        self.bitmap = displayio.Bitmap(self.w, self.h, 65535)
        self.grid = displayio.TileGrid(
            self.bitmap,
            pixel_shader=displayio.ColorConverter(
                input_colorspace=displayio.Colorspace.RGB565
            ),
        )
        self.grid.hidden = True

    def size_of(self, width):
        return self.w * self.h * 2 if width == self.w else None

    def set_image(self, width, pixels):
        bitmaptools.arrayblit(self.bitmap, pixels[: self.w * self.h * 2].cast("H"))


class Bar(Element):
    def __init__(self, spec):
        super().__init__(spec)
        self.palette = displayio.Palette(2)
        self.bitmap = displayio.Bitmap(self.w, self.h, 2)
        self.grid = displayio.TileGrid(self.bitmap, pixel_shader=self.palette)
        self.shown = 0

    def place(self, spec, bg):
        super().place(spec, bg)
        self.palette[0] = spec["back"]
        self.palette[1] = spec["color"]

    def size_of(self, width):
        return None  # takes no images

    def update(self, now):
        pos = position_ms
        if status == "playing":
            pos += now - received_ms
        filled = self.w * min(pos, length_ms) // length_ms if length_ms else 0
        if filled != self.shown:
            bitmaptools.fill_region(self.bitmap, 0, 0, self.w, self.h, 0)
            if filled:
                bitmaptools.fill_region(self.bitmap, 0, 0, filled, self.h, 1)
            self.shown = filled


class Volume(Element):
    """A box with the volume as text (an image from the PC) and a bar under it.

    Hidden until the volume changes, then shown for spec["ms"] milliseconds.
    """

    PAD = 4  # space around the bar
    BAR_H = 4

    def __init__(self, spec):
        super().__init__(spec)
        self.text_h = spec["th"]
        self.box_h = max(self.h, self.text_h + 2)  # always room for the text
        self.text = Text({"w": self.w - 4, "h": self.text_h})
        self.palette = displayio.Palette(3)
        self.bitmap = displayio.Bitmap(self.w, self.box_h, 3)
        self.grid = displayio.Group()
        self.grid.append(displayio.TileGrid(self.bitmap, pixel_shader=self.palette))
        self.grid.append(self.text.grid)
        self.grid.hidden = True
        # The bar only if there is room for it under the text
        self.bar = self.box_h >= self.text_h + self.BAR_H + 2 * self.PAD
        self.bar_y = self.box_h - self.PAD - self.BAR_H
        self.hide_ms = 0
        self.ms = 1500

    def fits(self, spec):
        return super().fits(spec) and spec["th"] == self.text_h

    def place(self, spec, bg):
        super().place(spec, bg)
        self.palette[0] = spec["box"]
        self.palette[1] = spec["color"]  # text and the filled part of the bar
        self.palette[2] = spec["back"]  # border and the empty part of the bar
        room = self.bar_y if self.bar else self.box_h
        self.text.place({"x": 2, "y": max(1, (room - self.text_h) // 2),
                         "color": spec["color"]}, spec["box"])
        self.ms = spec["ms"]

    def size_of(self, width):
        return self.text.size_of(width)

    def set_image(self, width, pixels):
        self.text.set_image(width, pixels)

    def show(self, percent):
        percent = max(0, min(100, int(percent)))
        w, h = self.w, self.box_h
        bitmaptools.fill_region(self.bitmap, 0, 0, w, h, 2)  # border
        bitmaptools.fill_region(self.bitmap, 1, 1, w - 1, h - 1, 0)
        if self.bar:
            x, y = self.PAD + 2, self.bar_y
            width = w - 2 * x
            filled = width * percent // 100
            bitmaptools.fill_region(self.bitmap, x, y, x + width, y + self.BAR_H, 2)
            if filled:
                bitmaptools.fill_region(self.bitmap, x, y, x + filled, y + self.BAR_H, 1)
        self.grid.hidden = False
        self.hide_ms = now_ms() + self.ms

    def update(self, now):
        if not self.grid.hidden and now >= self.hide_ms:
            self.grid.hidden = True


TYPES = {"text": Text, "cover": Cover, "bar": Bar, "volume": Volume}
elements = {}
scroll_step = 2
track_group = displayio.Group()
background_palette = displayio.Palette(1)
background = displayio.TileGrid(
    displayio.Bitmap(WIDTH, HEIGHT, 1), pixel_shader=background_palette
)

# Shown when there is no track or no PC
idle_group = displayio.Group()
idle_label = bitmap_label.Label(terminalio.FONT, text=" ", color=0xFFFFFF)
idle_label.anchor_point = (0.5, 0.5)
idle_label.anchored_position = (WIDTH // 2, HEIGHT // 2)
idle_group.append(idle_label)
idle_text = ""

# --- Player state (position is counted on the board between messages) ---
status = "none"
position_ms = 0
length_ms = 0
received_ms = 0


def show_idle(text):
    global status, idle_text
    status = "none"
    if text != idle_text:
        idle_label.text = text
        idle_text = text
    display.root_group = idle_group


def show_layout(layout):
    """Build the screen from the PC's settings."""
    global elements, scroll_step
    bg = layout["bg"]
    specs = layout["items"]
    while len(track_group):
        track_group.pop()
    # Free what no longer fits before making anything new
    elements = {
        spec["id"]: elements[spec["id"]]
        for spec in specs
        if spec["id"] in elements and elements[spec["id"]].fits(spec)
    }
    gc.collect()
    background_palette[0] = bg
    track_group.append(background)
    try:
        for spec in specs:
            if spec["id"] not in elements:
                elements[spec["id"]] = TYPES[spec["type"]](spec)
            element = elements[spec["id"]]
            element.place(spec, bg)
            track_group.append(element.grid)
    except MemoryError:
        send({"error": "not enough memory for this layout"})
    scroll_step = max(1, layout["speed"] * SCROLL_MS // 1000)
    display.brightness = layout["brightness"]


def show_state(message):
    global status, position_ms, length_ms, received_ms
    status = message["status"]
    if status == "none":
        show_idle("Nothing playing")
        return
    position_ms = int((message.get("pos") or 0) * 1000)
    length_ms = int((message.get("len") or 0) * 1000)
    received_ms = now_ms()
    if "cover" in elements:
        elements["cover"].grid.hidden = not message.get("cover")
    if display.root_group is not track_group:
        display.root_group = track_group


# --- Buttons (active low, internal pull-ups, debounced by keypad) ---
COMMANDS = ("prev", "playpause", "next")
HOLD_COMMANDS = {"prev": "rewind", "next": "forward"}  # sent again and again
VOLUME_SIGN = {"prev": -1, "next": 1}  # with play/pause held: volume down/up
VOLUME_TAP = 1  # percent per press
VOLUME_HOLD = 5  # percent per repeat while held
HOLD_MS = 500  # longer than this is a hold
REPEAT_MS = 250
held = None  # prev or next while it is down
holding = False  # True once the press has become a hold
hold_ms = 0  # when to send the next hold command
volume_key = False  # True if the held key changes the volume
playpause_down = False  # play/pause is held
playpause_used = False  # ... and has changed the volume, so its release does nothing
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
scratch = bytearray(HEIGHT * HEIGHT * 2)  # room for the largest image (cover)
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
    element = elements.get(header["img"])
    expected = element.size_of(header.get("w", 0)) if element else None
    size = header.get("len", 0)
    if not 0 < size <= len(scratch):
        print("Ignoring bad image")
        return
    if size != expected:
        header["img"] = None  # read its pixels, but don't use them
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
        element = elements.get(image["img"])
        if element:
            element.set_image(image["w"], scratch_view)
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
    elif "layout" in message:
        show_layout(message["layout"])
    elif "status" in message:
        show_state(message)
    elif "volume" in message and "volume" in elements:
        elements["volume"].show(message["volume"])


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


def send_command(cmd):
    print(cmd, "sent" if send({"cmd": cmd}) else "(PC not listening)")


def send_volume(key, percent):
    step = VOLUME_SIGN[key] * percent
    print("volume", step, "sent" if send({"cmd": "volume", "step": step}) else "(PC not listening)")


def check_buttons():
    """Play/pause acts when released; prev and next when released or held.

    While play/pause is held, prev and next change the volume instead: a press
    changes it by VOLUME_TAP percent, holding repeats in VOLUME_HOLD steps.
    """
    global held, holding, hold_ms, volume_key, playpause_down, playpause_used
    event = keys.events.get()
    if event:
        cmd = COMMANDS[event.key_number]
        if cmd == "playpause":
            if event.pressed:
                playpause_down = True
                playpause_used = False
            else:
                playpause_down = False
                if not playpause_used:  # else it was a volume combo
                    send_command(cmd)
        elif event.pressed:
            held = cmd
            holding = False
            hold_ms = now_ms() + HOLD_MS
            volume_key = playpause_down
            if volume_key:
                playpause_used = True
                send_volume(cmd, VOLUME_TAP)
        elif cmd == held:
            if not holding and not volume_key:
                send_command(cmd)
            held = None
    elif held and now_ms() >= hold_ms:
        holding = True
        hold_ms = now_ms() + REPEAT_MS
        if volume_key:
            send_volume(held, VOLUME_HOLD)
        else:
            send_command(HOLD_COMMANDS[held])


show_idle("Waiting for PC")
print("HiveDeck ready")
was_connected = False
while True:
    check_buttons()

    connected = data is not None and data.connected
    if was_connected and not connected:
        buffer = b""
        image = None
        show_idle("Waiting for PC")
    if connected and not was_connected:
        send({"cmd": "hello"})  # ask the PC for everything
    was_connected = connected

    receive()
    now = now_ms()
    if status != "none":
        for element in elements.values():
            element.update(now)
    time.sleep(0.005)
