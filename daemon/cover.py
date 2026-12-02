"""Loads cover art in the background and converts it for the board."""
import io
import threading
import urllib.parse
import urllib.request

from gi.repository import GLib
from PIL import Image, ImageOps

MAX_BYTES = 10_000_000
TIMEOUT_SECONDS = 5
MAX_TRIES = 3  # players sometimes announce a file before it is written


def read(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "file":
        with open(urllib.parse.unquote(parts.path), "rb") as file:
            data = file.read(MAX_BYTES + 1)
    elif parts.scheme in ("http", "https"):
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            data = response.read(MAX_BYTES + 1)
    else:
        raise ValueError(f"unsupported cover address: {parts.scheme}:")
    if len(data) > MAX_BYTES:
        raise ValueError("cover file too big")
    return data


def convert(data, size):
    """Image file -> size x size pixels, RGB565, low byte first."""
    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        image = ImageOps.fit(image, (size, size), Image.Resampling.LANCZOS)
    black = Image.new("RGBA", image.size, (0, 0, 0, 255))
    rgb = Image.alpha_composite(black, image).convert("RGB").tobytes()
    pixels = bytearray()
    for i in range(0, len(rgb), 3):
        r, g, b = rgb[i:i + 3]
        pixels += ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")
    return bytes(pixels)


class Cover:
    """The current cover; calls on_change (in the main loop) when it is ready."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.url = None
        self.size = 76
        self.pixels = None  # None: no cover

    def set(self, url, size):
        if (url, size) == (self.url, self.size):
            return
        if size != self.size:
            self.pixels = None  # wrong size for the board now
        self.url, self.size = url, size
        if url:
            # The old cover stays until the new one is ready
            self.load((url, size), 1)
        else:
            self.pixels = None

    def load(self, job, attempt):
        threading.Thread(target=self.work, args=(job, attempt), daemon=True).start()

    def work(self, job, attempt):
        try:
            pixels, error = convert(read(job[0]), job[1]), None
        except Exception as problem:  # a bad cover must never stop the daemon
            pixels, error = None, problem
        GLib.idle_add(self.done, job, attempt, pixels, error)

    def done(self, job, attempt, pixels, error):
        if job != (self.url, self.size):
            return False  # the track changed meanwhile
        if error and attempt < MAX_TRIES:
            GLib.timeout_add_seconds(1, self.retry, job, attempt + 1)
            return False
        if error:
            print(f"No cover: {error}", flush=True)
        self.pixels = pixels
        self.on_change()
        return False

    def retry(self, job, attempt):
        if job == (self.url, self.size):
            self.load(job, attempt)
        return False
