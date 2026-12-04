"""Draws one line of text in any script as a small grayscale image for the board.

Pango picks a fallback font for characters the main font lacks (kanji, kana,
Hangul, ...), so the board itself needs no fonts.
"""
import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

MAX_WIDTH = 1200  # keep these in step with firmware/code.py
MAX_BYTES = 8400


def text_height(size):
    return round(size * 1.4)


def source_width(height):
    """Widest scrolling image of this height that the board has room for."""
    return min(MAX_WIDTH, MAX_BYTES // height * 4)


def render(style, text, scroll, cjk=""):
    """Returns (width, height, pixels): 4 gray levels, 4 pixels per byte.

    The image is at least as wide as the element, so alignment is included.
    cjk: a font for what style["font"] lacks (e.g. Japanese, Korean); empty lets
    Pango choose.
    """
    height = text_height(style["size"])
    box = style["w"]
    limit = max(box, source_width(height)) if scroll else box
    surface = cairo.ImageSurface(cairo.FORMAT_A8, limit, height)
    context = cairo.Context(surface)
    layout = PangoCairo.create_layout(context)
    if not style["smooth"]:
        # Pixel fonts: every pixel fully on or off, and shapes left as designed
        options = cairo.FontOptions()
        options.set_antialias(cairo.ANTIALIAS_NONE)
        options.set_hint_style(cairo.HINT_STYLE_NONE)
        options.set_hint_metrics(cairo.HINT_METRICS_ON)
        PangoCairo.context_set_font_options(layout.get_context(), options)
    description = Pango.FontDescription()
    # A family list: Pango takes each character from the first font that has it
    description.set_family(f"{style['font']},{cjk}" if cjk else style["font"])
    description.set_weight(Pango.Weight.SEMIBOLD if style["bold"] else Pango.Weight.NORMAL)
    description.set_absolute_size(style["size"] * Pango.SCALE)
    layout.set_font_description(description)
    # Same code point, different shapes: prefer the Japanese form of kanji
    layout.get_context().set_language(Pango.Language.from_string("ja"))
    layout.context_changed()
    layout.set_single_paragraph_mode(True)
    layout.set_text(text, -1)
    ink, logical = layout.get_pixel_extents()
    used = max(1, ink.x + ink.width, logical.x + logical.width)
    space = max(0, box - used)
    left = {"left": 0, "center": space // 2, "right": space}[style["align"]]
    baseline = round(style["size"] * 1.05)
    context.move_to(left, baseline - layout.get_baseline() / Pango.SCALE)
    PangoCairo.show_layout(context, layout)
    surface.flush()

    width = min(limit, max(box, used))
    stride = surface.get_stride()
    source = bytes(surface.get_data())
    pixels = bytearray()
    for y in range(height):
        row = source[y * stride:y * stride + width].ljust((width + 3) // 4 * 4, b"\0")
        levels = [(value * 3 + 127) // 255 for value in row]
        for x in range(0, len(levels), 4):
            a, b, c, d = levels[x:x + 4]
            pixels.append(a << 6 | b << 4 | c << 2 | d)
    return width, height, bytes(pixels)


def render_pause(style, visible):
    """The pause symbol (two bars), or an empty image; same format as render()."""
    width, height = style["w"], style["h"]
    bar = max(1, round(width / 3))
    levels = [3 if visible and (x < bar or x >= width - bar) else 0 for x in range(width)]
    levels += [0] * (-width % 4)
    row = bytes(levels[x] << 6 | levels[x + 1] << 4 | levels[x + 2] << 2 | levels[x + 3]
                for x in range(0, len(levels), 4))
    return width, height, row * height
