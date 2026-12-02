"""Draws one line of text in any script as a small grayscale image for the board.

Pango picks a fallback font for characters the main font lacks (kanji, kana,
Hangul, ...), so the board itself needs no fonts.
"""
import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

MAX_WIDTH = 1200  # keep in step with firmware/code.py

# name: (font, size in pixels, image height, baseline from the top)
STYLES = {
    "title": ("Open Sans Semi-Bold", 20, 28, 21),
    "artist": ("Open Sans", 15, 22, 16),
}


def render(name, text):
    """Returns (width, height, pixels): 4 gray levels, 4 pixels per byte."""
    font, size, height, baseline = STYLES[name]
    surface = cairo.ImageSurface(cairo.FORMAT_A8, MAX_WIDTH, height)
    context = cairo.Context(surface)
    layout = PangoCairo.create_layout(context)
    description = Pango.FontDescription.from_string(font)
    description.set_absolute_size(size * Pango.SCALE)
    layout.set_font_description(description)
    # Same code point, different shapes: prefer the Japanese form of kanji
    layout.get_context().set_language(Pango.Language.from_string("ja"))
    layout.context_changed()
    layout.set_single_paragraph_mode(True)
    layout.set_text(text, -1)
    ink, logical = layout.get_pixel_extents()
    context.move_to(0, baseline - layout.get_baseline() / Pango.SCALE)
    PangoCairo.show_layout(context, layout)
    surface.flush()

    width = min(MAX_WIDTH, max(1, ink.x + ink.width, logical.x + logical.width))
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
