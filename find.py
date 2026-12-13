#!/usr/bin/env python3
"""Search and open records in the Planeslate database made by build_db.py.

    python3 find.py heathrow                  search airports, airlines, aircraft, ...
    python3 find.py search A320 -k aircraft   search one kind only
    python3 find.py show NZSP                 terminal overview (ICAO, IATA, type code or tail work)
    python3 find.py open airport:5054         HTML overview with images, opened in the browser

References look like kind:key, e.g. airport:5054, airline:AAA, aircraft:A109,
registration:0001053, place:1234, library:42. The search output shows them.
"""

import argparse
import html
import json
import re
import sqlite3
import subprocess
import sys
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "planeslate.db"
OVERVIEW_DIR = HERE / "overview"

# kind -> (table, key column)
KINDS = {
    "airport": ("airports", "id"),
    "airline": ("airlines", "key"),
    "aircraft": ("aircraft", "key"),
    "registration": ("registrations", "key"),
    "place": ("places", "id"),
    "library": ("library", "id"),
}
INTEGER_KEY_KINDS = {"airport", "place", "library"}
COMMANDS = ("search", "show", "open")
SKIPPED_FIELDS = {"maps", "runways"}  # shown in their own sections
IMAGE_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg"}


def connect(path):
    if not path.exists():
        sys.exit(f"no database at {path}; run build_db.py first (or pass --db)")
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def resolve(db, text):
    """Turn 'airport:5054' or a code like NZSP, BAW, A109 or a tail number into (kind, key)."""
    kind, colon, key = text.partition(":")
    if colon and kind in KINDS:
        return kind, int(key) if kind in INTEGER_KEY_KINDS else key

    code = text.strip().upper()
    lookups = [
        ("airport", "SELECT id FROM airports WHERE icao = ? OR iata = ? OR ident = ? LIMIT 1", (code, code, code)),
        ("airline", "SELECT key FROM airlines WHERE icao = ? OR iata = ? LIMIT 1", (code, code)),
        ("aircraft", "SELECT key FROM aircraft WHERE key = ? OR icao = ? OR iata_type = ? LIMIT 1", (code, code, code)),
        ("registration", "SELECT key FROM registrations WHERE UPPER(registration) = ? LIMIT 1", (code,)),
    ]
    for kind, sql, params in lookups:
        row = db.execute(sql, params).fetchone()
        if row:
            return kind, row[0]
    sys.exit(f"no record matches '{text}'; try: find.py search {text}")


def ref_of(kind, key):
    return f"{kind}:{key}"


def title_of(db, ref):
    row = db.execute("SELECT title FROM search WHERE ref = ?", (ref,)).fetchone()
    return row[0] if row else ref


def fetch_record(db, kind, key):
    table, column = KINDS[kind]
    row = db.execute(f"SELECT raw FROM {table} WHERE {column} = ?", (key,)).fetchone()
    if row is None:
        sys.exit(f"{ref_of(kind, key)} not found")
    return json.loads(row[0])


def as_text(value, limit=None):
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    if limit and len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def flat_fields(record):
    """Top-level fields, with one level of nested dicts spread into dotted names."""
    for key, value in record.items():
        if key in SKIPPED_FIELDS or value in (None, "", [], {}):
            continue
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                if sub_value not in (None, "", [], {}):
                    yield f"{key}.{sub_key}", sub_value
        else:
            yield key, value


def search(db, query, kind=None, limit=25):
    terms = re.findall(r"\w+", query)
    if not terms:
        sys.exit("nothing to search for")
    match = " ".join(f'"{term}"*' for term in terms)
    sql = "SELECT ref, title FROM search WHERE search MATCH ?"
    params = [match]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY rank LIMIT ?"
    params.append(limit)
    rows = db.execute(sql, params).fetchall()
    if not rows:
        print("no matches")
    for ref, title in rows:
        print(f"{ref:<22} {title}")


def sections(db, kind, key):
    """Related facts as (heading, lines) pairs, used by both show and open."""
    if kind == "airport":
        runways = db.execute(
            "SELECT ends, length_m, width_m, surface, lighted, closed FROM runways WHERE airport_id = ?", (key,)
        ).fetchall()
        lines = [f"{ends or '?'}: {length:.0f} x {width:.0f} m, {surface or 'unknown surface'}"
                 f"{', lit' if lighted else ''}{', CLOSED' if closed else ''}"
                 for ends, length, width, surface, lighted, closed in runways if length and width]
        return [("Runways", lines)]
    if kind == "airline":
        aliases = [row[0] for row in db.execute(
            "SELECT alias_key FROM airline_aliases WHERE airline_key = ? ORDER BY alias_key", (key,))]
        regs = db.execute("SELECT COUNT(*) FROM registrations WHERE airline_key = ?", (key,)).fetchone()[0]
        images = db.execute("SELECT COUNT(*) FROM library WHERE airline = ?", (key,)).fetchone()[0]
        return [("Codes", aliases), ("Counts", [f"{regs} registrations", f"{images} library images"])]
    if kind == "aircraft":
        regs = db.execute("SELECT key, registration, airline_key FROM registrations WHERE aircraft_key = ? "
                          "ORDER BY registration LIMIT 15", (key,)).fetchall()
        total = db.execute("SELECT COUNT(*) FROM registrations WHERE aircraft_key = ?", (key,)).fetchone()[0]
        images = db.execute("SELECT COUNT(*) FROM library WHERE type_code = ?", (key,)).fetchone()[0]
        lines = [f"{reg} ({title_of(db, ref_of('airline', airline))})"
                 for _, reg, airline in regs]
        return [("Registrations", [f"{total} in total"] + lines), ("Counts", [f"{images} library images"])]
    if kind == "registration":
        airline, aircraft = db.execute(
            "SELECT airline_key, aircraft_key FROM registrations WHERE key = ?", (key,)).fetchone()
        links = []
        if airline:
            links.append(f"airline  {ref_of('airline', airline)}  {title_of(db, ref_of('airline', airline))}")
        if aircraft:
            links.append(f"aircraft {ref_of('aircraft', aircraft)}  {title_of(db, ref_of('aircraft', aircraft))}")
        return [("Links", links)]
    return []


def image_rows(db, kind, key):
    """(caption, sha256, mime, width, height) for every image linked to a record."""
    if kind == "airport":
        rows = db.execute(
            "SELECT role, sha256, width, height FROM airport_images WHERE airport_id = ? ORDER BY role", (key,))
    elif kind == "airline":
        rows = db.execute(
            "SELECT COALESCE(source_filename, asset_type), sha256, width, height FROM library WHERE airline = ?", (key,))
    elif kind == "aircraft":
        rows = db.execute(
            "SELECT COALESCE(source_filename, asset_type), sha256, width, height FROM library WHERE type_code = ?", (key,))
    elif kind == "library":
        rows = db.execute(
            "SELECT COALESCE(source_filename, asset_type), sha256, width, height FROM library WHERE id = ?", (key,))
    else:
        return []
    found = []
    for caption, sha, width, height in rows:
        mime = db.execute("SELECT mime FROM assets WHERE sha256 = ?", (sha,)).fetchone()[0]
        found.append((caption, sha, mime, width, height))
    return found


def show(db, text):
    kind, key = resolve(db, text)
    ref = ref_of(kind, key)
    record = fetch_record(db, kind, key)
    title = title_of(db, ref)
    print(f"{ref}  {title}")
    print("-" * min(max(len(ref) + len(title) + 2, 20), 100))
    for name, value in flat_fields(record):
        print(f"{name:<28} {as_text(value, limit=160)}")
    for heading, lines in sections(db, kind, key):
        if lines:
            print(f"\n{heading}:")
            for line in lines:
                print(f"  {line}")
    images = image_rows(db, kind, key)
    if images:
        print(f"\nImages: {len(images)} (use: find.py open {ref})")


def write_image(db, sha, mime):
    folder = OVERVIEW_DIR / "images"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sha}.{IMAGE_EXTENSIONS.get(mime, 'bin')}"
    if not path.exists():
        data = db.execute("SELECT data FROM assets WHERE sha256 = ?", (sha,)).fetchone()[0]
        path.write_bytes(data)
    return f"images/{path.name}"


def render_page(db, kind, key, title, record):
    rows = "".join(f"<tr><th>{html.escape(name)}</th><td>{html.escape(as_text(value))}</td></tr>"
                   for name, value in flat_fields(record))
    parts = []
    for heading, lines in sections(db, kind, key):
        if lines:
            items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
            parts.append(f"<h2>{html.escape(heading)}</h2><ul>{items}</ul>")
    figures = []
    for caption, sha, mime, width, height in image_rows(db, kind, key):
        src = write_image(db, sha, mime)
        size = f"{width} x {height}" if width and height else ""
        figures.append(f'<figure><a href="{src}"><img src="{src}" alt=""></a>'
                       f"<figcaption>{html.escape(str(caption))} {size}</figcaption></figure>")
    if figures:
        parts.append(f'<h2>Images</h2><div class="images">{"".join(figures)}</div>')
    return PAGE.format(title=html.escape(title), rows=rows, sections="\n".join(parts))


PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ font: 14px -apple-system, system-ui, sans-serif; margin: 2rem; color: #222; }}
  h1 {{ font-size: 1.3rem; margin-bottom: 1rem; }}
  h2 {{ font-size: 1rem; margin-top: 2rem; }}
  table {{ border-collapse: collapse; }}
  th {{ text-align: left; font-weight: 500; color: #555; padding: .15rem 1.2rem .15rem 0; vertical-align: top; }}
  td {{ padding: .15rem 0; white-space: pre-wrap; }}
  .images {{ display: flex; flex-wrap: wrap; gap: 1.2rem; }}
  figure {{ margin: 0; max-width: 560px; }}
  img {{ max-width: 560px; max-height: 360px; border: 1px solid #ddd; }}
  figcaption {{ color: #555; margin-top: .3rem; }}
</style>
<h1>{title}</h1>
<table>{rows}</table>
{sections}
</html>
"""


def open_overview(db, text):
    kind, key = resolve(db, text)
    ref = ref_of(kind, key)
    title = title_of(db, ref)
    record = fetch_record(db, kind, key)
    OVERVIEW_DIR.mkdir(exist_ok=True)
    page = OVERVIEW_DIR / f"{kind}-{re.sub(r'[^A-Za-z0-9._-]', '_', str(key))}.html"
    page.write_text(render_page(db, kind, key, f"{ref}  {title}", record), encoding="utf-8")
    if sys.platform == "darwin":
        subprocess.run(["open", str(page)], check=False)
    else:
        webbrowser.open(page.as_uri())
    print(f"overview: {page}")


def main():
    argv = sys.argv[1:]
    if argv and argv[0] not in COMMANDS and argv[0] not in ("-h", "--help"):
        argv.insert(0, "search")  # bare query: find.py heathrow

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", type=Path, default=DEFAULT_DB, help="database from build_db.py")
    parser = argparse.ArgumentParser(description="Search and open Planeslate records.")
    commands = parser.add_subparsers(dest="command", required=True)

    search_cmd = commands.add_parser("search", parents=[common], help="full-text search across all records")
    search_cmd.add_argument("query", nargs="+")
    search_cmd.add_argument("-k", "--kind", choices=sorted(KINDS), help="only this kind of record")
    search_cmd.add_argument("-n", "--limit", type=int, default=25)

    show_cmd = commands.add_parser("show", parents=[common], help="print an overview in the terminal")
    show_cmd.add_argument("ref", help="airport:5054, NZSP, BAW, A109, tail number, ...")

    open_cmd = commands.add_parser("open", parents=[common], help="write an HTML overview with images and open it")
    open_cmd.add_argument("ref", help="same forms as show")

    args = parser.parse_args(argv)
    db = connect(args.db)
    if args.command == "search":
        search(db, " ".join(args.query), args.kind, args.limit)
    elif args.command == "show":
        show(db, args.ref)
    else:
        open_overview(db, args.ref)


if __name__ == "__main__":
    main()
