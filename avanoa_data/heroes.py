"""Render airline hero images: the airline's plane over each of the four cloud backgrounds.

Only the plane and the sky are drawn. The apps put the logo, name, status and route on top,
so the top and bottom bands of the image are left calm for them.

The plane art is a flat side view about 640 px wide, so 1600 px is about as wide as a hero
can go before the plane looks soft.
"""

import io
import re
import tomllib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .card import sha256_hex
from .model import Asset, path_key

VARIANTS = {  # variant -> background file in cloud-backgrounds/
    "morning": "morning-4k.png",
    "day": "daytime-4k.png",
    "afternoon": "afternoon-4k.png",
    "night": "night-4k.png",
}
SIZES = {"": (1600, 900), "-800": (800, 450)}  # path suffix -> (width, height)
PLANE_WIDTH = 0.80      # plane width as a share of the image width
PLANE_MAX_HEIGHT = 0.36 # ... unless that would make it taller than this share of the height
PLANE_CENTRE_Y = 0.50   # vertical centre of the plane; the top and bottom ~25% stay clear for the app
WEBP_QUALITY = 88

# Light grading so the plane sits in each scene: (red, green, blue) multipliers, then brightness.
GRADES = {
    "morning": ((1.04, 0.98, 0.92), 0.97),
    "day": ((1.00, 1.00, 1.00), 1.00),
    "afternoon": ((1.06, 0.96, 0.90), 0.93),
    "night": ((0.78, 0.84, 1.00), 0.58),
}
# Size ranking used when an airline has no registrations to pick its aircraft from.
SYMBOL_RANK = {"airliner_heavy": 3, "airliner_standard": 2, "business_jet": 1}
# Freighter art (B747-8F, B777F, "Lufthansa Cargo", ...) is a poor fit for a travel brand.
FREIGHTER_MODEL = re.compile(r"F$")  # model names ending in F: B747-8F, B777F, B767-300ERF
CARGO_WORDS = re.compile(r"cargo|freight", re.IGNORECASE)


def is_freighter(source_name):
    if not source_name:
        return False
    model, _, operator = Path(source_name).stem.partition("_")
    return bool(FREIGHTER_MODEL.search(model) or CARGO_WORDS.search(operator))


@dataclass(frozen=True)
class HeroJob:
    airline_key: str
    aircraft_type: str
    livery: Path          # source PNG of the livery
    livery_sha256: str


def load_overrides(path):
    path = Path(path)
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in (data.get("airlines") or {}).items()}


def choose(dataset, overrides=None, only=None):
    """One HeroJob per airline with plane art: an override, else its most-registered type, else its biggest."""
    overrides = overrides or {}
    symbols = {row["icao"]: row["radar_symbol"] for row in dataset.tables["aircraft_types"]}
    registered = Counter((row["airline_key"], row["aircraft_type"]) for row in dataset.tables["registrations"])
    liveries = {}
    for row in dataset.tables["airline_assets"]:
        if row["role"] == "livery" and row["aircraft_type"]:
            liveries.setdefault(row["airline_key"], {})[row["aircraft_type"]] = dataset.assets[row["asset_path"]]

    jobs, problems = [], []
    for airline_key in sorted(liveries):
        if only and airline_key not in only:
            continue
        types = liveries[airline_key]
        wanted = overrides.get(airline_key)
        if wanted and wanted not in types:
            problems.append(f"override {airline_key}={wanted}: no livery of that type (has {', '.join(sorted(types))})")
            wanted = None
        aircraft_type = wanted or max(types, key=lambda t: (
            not is_freighter(types[t].source_name),
            registered[(airline_key, t)],
            SYMBOL_RANK.get(symbols.get(t), 0),
            _neg(t),
        ))
        asset = types[aircraft_type]
        jobs.append(HeroJob(airline_key, aircraft_type, asset.source, asset.sha256))
    return jobs, problems


def _neg(text):
    """Sort key that makes max() prefer the alphabetically first type on a tie."""
    return tuple(-ord(ch) for ch in text)


# -- rendering (runs in worker processes) ---------------------------------------------------

_BACKGROUNDS = {}


def _init_worker(backgrounds_dir):
    from PIL import Image
    for variant, name in VARIANTS.items():
        with Image.open(Path(backgrounds_dir) / name) as image:
            _BACKGROUNDS[variant] = {
                suffix: _cover(image.convert("RGB"), size) for suffix, size in SIZES.items()
            }


def _cover(image, size):
    """Scale and centre-crop an image to fill size exactly."""
    from PIL import Image
    width, height = size
    scale = max(width / image.width, height / image.height)
    resized = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _grade(plane, variant):
    from PIL import ImageEnhance
    (r, g, b), brightness = GRADES[variant]
    red, green, blue, alpha = plane.split()
    red = red.point(lambda v: min(255, round(v * r)))
    green = green.point(lambda v: min(255, round(v * g)))
    blue = blue.point(lambda v: min(255, round(v * b)))
    from PIL import Image
    graded = Image.merge("RGB", (red, green, blue))
    if brightness != 1.0:
        graded = ImageEnhance.Brightness(graded).enhance(brightness)
    graded.putalpha(alpha)
    return graded


def compose(background, livery, variant):
    """Place a livery (RGBA) on a background (RGB); returns a new RGB image."""
    from PIL import Image, ImageFilter
    canvas = background.copy()
    width, height = canvas.size
    plane = livery.crop(livery.getchannel("A").getbbox() or (0, 0, livery.width, livery.height))
    scale = min(width * PLANE_WIDTH / plane.width, height * PLANE_MAX_HEIGHT / plane.height)
    plane = plane.resize((round(plane.width * scale), round(plane.height * scale)), Image.LANCZOS)
    plane = _grade(plane, variant)
    x = (width - plane.width) // 2
    y = round(height * PLANE_CENTRE_Y - plane.height / 2)

    # A soft shadow a little below the plane gives it depth without looking like it sits on the clouds.
    blur = max(2, round(plane.height * 0.08))
    shadow_alpha = plane.getchannel("A").point(lambda v: round(v * (0.45 if variant == "night" else 0.28)))
    pad = blur * 3
    shadow = Image.new("L", (plane.width + pad * 2, plane.height + pad * 2), 0)
    shadow.paste(shadow_alpha, (pad, pad))
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    offset = round(plane.height * 0.10)
    canvas.paste(Image.new("RGB", shadow.size, (10, 18, 40)), (x - pad, y - pad + offset), shadow)

    canvas.paste(plane, (x, y), plane)
    return canvas


def _render(job, out_dir):
    """Render one airline's heroes; returns [(relative path, variant, sha256, bytes, w, h)]."""
    from PIL import Image
    results = []
    with Image.open(job.livery) as image:
        livery = image.convert("RGBA")
    folder = f"airlines/{path_key(job.airline_key)}"
    for variant in VARIANTS:
        for suffix, size in SIZES.items():
            image = compose(_BACKGROUNDS[variant][suffix], livery, variant)
            buffer = io.BytesIO()
            image.save(buffer, "WEBP", quality=WEBP_QUALITY, method=6)
            data = buffer.getvalue()
            relative = f"{folder}/hero-{variant}{suffix}.webp"
            target = Path(out_dir) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            results.append((relative, variant, sha256_hex(data), len(data), *size))
    return job, results


def render(jobs, backgrounds_dir, out_dir, workers=None):
    """Render every job into out_dir; returns (assets, airline_asset_rows)."""
    assets, rows = [], []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker,
                             initargs=(str(backgrounds_dir),)) as pool:
        futures = [pool.submit(_render, job, str(out_dir)) for job in jobs]
        for future in futures:
            job, results = future.result()
            for relative, variant, digest, size, width, height in results:
                assets.append(Asset(path=relative, sha256=digest, mime="image/webp", width=width,
                                    height=height, bytes=size, source=Path(out_dir) / relative))
                rows.append({"asset_path": relative, "airline_key": job.airline_key, "role": "hero",
                             "aircraft_type": job.aircraft_type, "variant": variant})
    return assets, rows


def contact_sheet(out_dir, airline_keys, target, columns=4):
    """One PNG grid: a row per airline, a column per time of day, using the 800 px heroes."""
    from PIL import Image, ImageDraw
    cell_w, cell_h = SIZES["-800"]
    label_h = 28
    sheet = Image.new("RGB", (cell_w * columns, (cell_h + label_h) * len(airline_keys)), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    for row, key in enumerate(airline_keys):
        top = row * (cell_h + label_h)
        draw.text((8, top + 7), key, fill=(230, 230, 230))
        for column, variant in enumerate(list(VARIANTS)[:columns]):
            path = Path(out_dir) / f"airlines/{path_key(key)}/hero-{variant}-800.webp"
            if path.is_file():
                with Image.open(path) as image:
                    sheet.paste(image.convert("RGB"), (column * cell_w, top + label_h))
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(target)
    return target
