"""Settings shared by the daemon and the settings app (a JSON file)."""
import copy
import json
import os
import re
from pathlib import Path

PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
PATH = PATH / "hivedeck" / "config.json"
PRESETS = PATH.with_name("presets.json")
WIDTH, HEIGHT = 284, 76


def text(x, y, w, size, color, show=True, bold=False, align="left"):
    return {"show": show, "x": x, "y": y, "w": w, "font": "Open Sans", "size": size,
            "bold": bold, "smooth": True, "color": color, "align": align}


DEFAULT = {
    "background": "#000000",
    "brightness": 100,  # percent
    "scroll_speed": 40,  # pixels per second
    "players": {"mode": "all", "names": []},  # mode: all, only, ignore
    # Drawn in this order, so later ones are on top
    "elements": {
        "cover": {"show": True, "x": 0, "y": 0, "w": 76},
        "bar": {"show": True, "x": 84, "y": 53, "w": 196, "h": 4,
                "color": "#ffb000", "back": "#303030"},
        "title": text(84, 0, 196, 20, "#ffffff", bold=True),
        "artist": text(84, 28, 196, 15, "#b0b0b0"),
        "album": text(84, 40, 196, 11, "#909090", show=False),
        "pos": text(84, 59, 60, 11, "#909090"),
        "state": text(152, 59, 60, 11, "#909090", align="center"),
        "len": text(220, 59, 60, 11, "#909090", align="right"),
        "player": text(84, 59, 100, 11, "#909090", show=False),
        "pause": {"show": False, "x": 22, "y": 22, "w": 32, "h": 32, "color": "#ffffff"},
    },
}
SCROLLING = ("title", "artist", "album")  # the others are cut off if too long
LIMITS = {"x": (0, WIDTH - 1), "y": (0, HEIGHT - 1), "h": (1, HEIGHT),
          "size": (8, 48), "brightness": (5, 100), "scroll_speed": (10, 120)}
CHOICES = {"align": ("left", "center", "right"), "mode": ("all", "only", "ignore")}


def valid(key, value, default):
    """value if it makes sense, otherwise the default."""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        low, high = LIMITS.get(key, (4, WIDTH))
        return max(low, min(high, int(value)))
    if isinstance(default, list):
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else default
    if not isinstance(value, str):
        return default
    if default.startswith("#"):
        return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else default
    if key in CHOICES:
        return value if value in CHOICES[key] else default
    return value


def merge(default, loaded):
    if not isinstance(loaded, dict):
        loaded = {}
    result = {}
    for key, value in default.items():
        if isinstance(value, dict):
            result[key] = merge(value, loaded.get(key))
        else:
            result[key] = valid(key, loaded[key], value) if key in loaded else copy.copy(value)
    return result


def clean(loaded):
    """Fill in what is missing and correct what is out of range."""
    config = merge(DEFAULT, loaded)
    for name, item in config["elements"].items():
        if name == "cover":
            item["w"] = max(16, min(76, item["w"]))
        item["w"] = max(4, min(item["w"], WIDTH - item["x"]))
        if "h" in item:
            item["h"] = max(1, min(item["h"], HEIGHT - item["y"]))
    return config


def load():
    try:
        return clean(json.loads(PATH.read_text()))
    except (OSError, ValueError):
        return clean({})


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False))
    os.replace(temporary, path)  # nobody ever sees a half-written file


def save(config):
    write_json(PATH, config)


def load_presets():
    """Saved presets by name. Raises ValueError if the file is damaged."""
    try:
        presets = json.loads(PRESETS.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(presets, dict):
        raise ValueError("the presets file is damaged")
    return {name: clean(preset) for name, preset in presets.items()}


def save_presets(presets):
    write_json(PRESETS, presets)
