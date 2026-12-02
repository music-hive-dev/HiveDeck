"""HiveDeck hardware test: checks screen offsets, rotation, colors and buttons."""
import board
import busio
import displayio
import keypad
import terminalio
from adafruit_display_text import label
from adafruit_st7789 import ST7789
from fourwire import FourWire

# --- Change these if the picture is shifted or upside down ---
COLSTART = 82
ROWSTART = 18
ROTATION = 90  # 90 or 270

WIDTH = 284
HEIGHT = 76

# --- Screen ---
displayio.release_displays()  # free the pins after a soft reload
spi = busio.SPI(clock=board.GP18, MOSI=board.GP19)
bus = FourWire(
    spi,
    command=board.GP16,
    chip_select=board.GP17,
    reset=board.GP20,
    baudrate=24_000_000,  # lower this if the picture is garbled
)
display = ST7789(
    bus,
    width=WIDTH,
    height=HEIGHT,
    rotation=ROTATION,
    colstart=COLSTART,
    rowstart=ROWSTART,
    backlight_pin=board.GP21,
    backlight_on_high=False,  # this module lights up when BLK is low
)

# The driver's setup turns color inversion on, but this panel needs it off
bus.send(0x20, b"")  # INVOFF

# --- Test picture ---
palette = displayio.Palette(6)
palette[0] = 0x000000  # background
palette[1] = 0xFFFFFF  # border
palette[2] = 0xFF0000  # red
palette[3] = 0x00FF00  # green
palette[4] = 0x0000FF  # blue
palette[5] = 0xFFFF00  # yellow
bitmap = displayio.Bitmap(WIDTH, HEIGHT, len(palette))


def fill(x0, y0, w, h, color):
    for y in range(y0, y0 + h):
        for x in range(x0, x0 + w):
            bitmap[x, y] = color


# A 1-pixel border on the outermost pixels: all four sides must be visible
fill(0, 0, WIDTH, 1, 1)
fill(0, HEIGHT - 1, WIDTH, 1, 1)
fill(0, 0, 1, HEIGHT, 1)
fill(WIDTH - 1, 0, 1, HEIGHT, 1)

# A different color in each corner, just inside the border
fill(1, 1, 10, 10, 2)  # top left: red
fill(WIDTH - 11, 1, 10, 10, 3)  # top right: green
fill(1, HEIGHT - 11, 10, 10, 4)  # bottom left: blue
fill(WIDTH - 11, HEIGHT - 11, 10, 10, 5)  # bottom right: yellow

group = displayio.Group()
group.append(displayio.TileGrid(bitmap, pixel_shader=palette))
text = label.Label(
    terminalio.FONT,
    text="Press a button",
    scale=2,
    anchor_point=(0.5, 0.5),
    anchored_position=(WIDTH // 2, HEIGHT // 2),
)
group.append(text)
display.root_group = group

# --- Buttons (active low, internal pull-ups, debounced by keypad) ---
# Watch every free header pin, so a wire on the wrong pin shows up too.
# GP16-GP21 belong to the screen.
NAMES = {1: "prev", 0: "playpause", 2: "next"}
GPIOS = tuple(range(16)) + (22, 26, 27, 28)
keys = keypad.Keys(
    tuple(getattr(board, f"GP{n}") for n in GPIOS),
    value_when_pressed=False,
    pull=True,
)

print("HiveDeck hardware test ready (all pins)")
while True:
    event = keys.events.get()
    if event:
        gpio = GPIOS[event.key_number]
        state = "pressed" if event.pressed else "released"
        message = f"GP{gpio} {NAMES.get(gpio, '?')} {state}"
        print(message)
        text.text = message
