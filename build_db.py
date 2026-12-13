#!/usr/bin/env python3
"""Convert a Planeslate SD card into one SQLite database.

    python3 build_db.py "/path/to/plus_1280-sd-card-1.0.41" [-o planeslate.db]

Every catalog file and library image is checked against its manifest sha256
first, so a bad copy of the card fails here instead of producing a bad
database. Images (library, airport logos and maps) are stored as BLOBs, so the
database works without the SD card attached.
"""

import argparse
import gzip
import hashlib
import json
import os
import sqlite3
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

AIRPORT_MAGIC = b"PSA3"
# airports.bin: a 16-byte header, then fixed 64-byte records, then the blobs
# the records point at (JSON per airport, plus PNG logos and maps).
# Record: numeric id, u64 lookup key (not needed), blob offset, blob length,
# kind code (not needed), sha256 of the blob, 8 bytes of padding.
AIRPORT_HEADER = struct.Struct("<4sIII")
AIRPORT_RECORD = struct.Struct("<IQIII32s8x")

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE assets (
    sha256 TEXT PRIMARY KEY,
    mime TEXT,
    width INTEGER,
    height INTEGER,
    bytes INTEGER,
    data BLOB
);

CREATE TABLE airports (
    id INTEGER PRIMARY KEY,
    oa_id TEXT,
    ident TEXT,
    icao TEXT,
    iata TEXT,
    name TEXT,
    city TEXT,
    country TEXT,
    country_name TEXT,
    latitude REAL,
    longitude REAL,
    elevation_m REAL,
    type TEXT,
    scheduled_service INTEGER,
    passengers INTEGER,
    passengers_year INTEGER,
    gates INTEGER,
    website TEXT,
    wikipedia_url TEXT,
    description_en TEXT,
    description_de TEXT,
    raw TEXT
);
CREATE INDEX airports_icao ON airports(icao);
CREATE INDEX airports_iata ON airports(iata);
CREATE INDEX airports_ident ON airports(ident);
CREATE INDEX airports_country ON airports(country);

CREATE TABLE runways (
    airport_id INTEGER REFERENCES airports(id),
    ends TEXT,
    length_m REAL,
    width_m REAL,
    surface TEXT,
    lighted INTEGER,
    closed INTEGER
);
CREATE INDEX runways_airport ON runways(airport_id);

CREATE TABLE airport_images (
    airport_id INTEGER REFERENCES airports(id),
    role TEXT,
    sha256 TEXT REFERENCES assets(sha256),
    width INTEGER,
    height INTEGER,
    details TEXT
);
CREATE INDEX airport_images_airport ON airport_images(airport_id);

CREATE TABLE places (
    id INTEGER PRIMARY KEY,
    name TEXT,
    country TEXT,
    latitude REAL,
    longitude REAL,
    timezone TEXT,
    raw TEXT
);
CREATE INDEX places_name ON places(name);
CREATE INDEX places_country ON places(country);

CREATE TABLE aircraft (
    key TEXT PRIMARY KEY,
    icao TEXT,
    iata_type TEXT,
    manufacturer TEXT,
    model TEXT,
    planeslate_name TEXT,
    aircraft_type TEXT,
    engine_count TEXT,
    engine_type TEXT,
    livery_name TEXT,
    radar_symbol TEXT,
    radar_shape TEXT,
    service_role TEXT,
    wake_turbulence_category TEXT,
    description_en TEXT,
    description_de TEXT,
    type_data TEXT,
    raw TEXT
);
CREATE INDEX aircraft_icao ON aircraft(icao);

CREATE TABLE airlines (
    key TEXT PRIMARY KEY,
    id TEXT,
    airline_name TEXT,
    full_name TEXT,
    callsign TEXT,
    iata TEXT,
    icao TEXT,
    icao_ambiguous INTEGER,
    country_code TEXT,
    registered_in TEXT,
    corporate INTEGER,
    military INTEGER,
    logo_ref TEXT,
    updated_at TEXT,
    wikipedia_url_en TEXT,
    wikipedia_url_de TEXT,
    description_en TEXT,
    description_de TEXT,
    special_text TEXT,
    registration_assignment_required INTEGER,
    alliance_chunk TEXT,
    sources TEXT,
    raw TEXT
);
CREATE INDEX airlines_icao ON airlines(icao);
CREATE INDEX airlines_iata ON airlines(iata);

CREATE TABLE airline_aliases (
    alias_key TEXT,
    scheme TEXT,
    code TEXT,
    airline_key TEXT
);
CREATE INDEX airline_aliases_airline ON airline_aliases(airline_key);

CREATE TABLE registrations (
    key TEXT PRIMARY KEY,
    registration TEXT,
    aircraft_key TEXT,
    airline_key TEXT,
    operator TEXT,
    service_role TEXT,
    livery TEXT,
    special TEXT,
    assignment_confirmed INTEGER,
    raw TEXT
);
CREATE INDEX registrations_registration ON registrations(registration);
CREATE INDEX registrations_aircraft ON registrations(aircraft_key);
CREATE INDEX registrations_airline ON registrations(airline_key);

CREATE TABLE library (
    id INTEGER PRIMARY KEY,
    sha256 TEXT REFERENCES assets(sha256),
    path TEXT,
    airline TEXT,
    type_code TEXT,
    asset_type TEXT,
    review_status TEXT,
    layout TEXT,
    width INTEGER,
    height INTEGER,
    bytes INTEGER,
    source_filename TEXT,
    raw TEXT
);
CREATE INDEX library_airline ON library(airline);
CREATE INDEX library_type ON library(type_code);

CREATE VIRTUAL TABLE search USING fts5(
    kind UNINDEXED,
    ref UNINDEXED,
    title,
    body,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

AIRCRAFT_COLUMNS = [
    "key", "icao", "iata_type", "manufacturer", "model", "planeslate_name",
    "aircraft_type", "engine_count", "engine_type", "livery_name", "radar_symbol",
    "radar_shape", "service_role", "wake_turbulence_category", "description_en",
    "description_de", "type_data", "raw",
]
AIRLINE_COLUMNS = [
    "key", "id", "airline_name", "full_name", "callsign", "iata", "icao",
    "icao_ambiguous", "country_code", "registered_in", "corporate", "military",
    "logo_ref", "updated_at", "wikipedia_url_en", "wikipedia_url_de",
    "description_en", "description_de", "special_text",
    "registration_assignment_required", "alliance_chunk", "sources", "raw",
]
REGISTRATION_COLUMNS = [
    "key", "registration", "aircraft_key", "airline_key", "operator",
    "service_role", "livery", "special", "assignment_confirmed", "raw",
]
LIBRARY_COLUMNS = [
    "id", "sha256", "path", "airline", "type_code", "asset_type", "review_status",
    "layout", "width", "height", "bytes", "source_filename", "raw",
]
AIRPORT_COLUMNS = [
    "id", "oa_id", "ident", "icao", "iata", "name", "city", "country", "country_name",
    "latitude", "longitude", "elevation_m", "type", "scheduled_service", "passengers",
    "passengers_year", "gates", "website", "wikipedia_url", "description_en",
    "description_de", "raw",
]

def joined(*columns):
    return " || ' ' || ".join(f"coalesce({column}, '')" for column in columns)


# (kind, source table, ref expression, title expression, body expression)
SEARCH_SOURCES = [
    ("airport", "airports", "'airport:' || id",
     "coalesce(nullif(icao, ''), nullif(ident, ''), oa_id) || ' - ' || coalesce(name, '')",
     joined("ident", "icao", "iata", "name", "city", "country_name", "type",
            "description_en", "description_de")),
    ("airline", "airlines", "'airline:' || key",
     "coalesce(nullif(airline_name, ''), key)"
     " || coalesce(' (' || nullif(coalesce(nullif(icao, ''), nullif(iata, '')), '') || ')', '')",
     joined("airline_name", "full_name", "icao", "iata", "callsign", "country_code",
            "registered_in", "description_en")),
    ("aircraft", "aircraft", "'aircraft:' || key",
     "coalesce(nullif(planeslate_name, ''), nullif(model, ''), key) || ' [' || key || ']'",
     joined("key", "icao", "iata_type", "manufacturer", "model", "planeslate_name",
            "aircraft_type", "description_en")),
    ("registration", "registrations", "'registration:' || key",
     "registration || ' (' || coalesce(aircraft_key, '?') || ')'",
     joined("registration", "aircraft_key", "operator")
     + " || ' ' || coalesce((SELECT airline_name FROM airlines"
       " WHERE airlines.key = registrations.airline_key), '')"),
    ("place", "places", "'place:' || id",
     "name || ', ' || coalesce(country, '')",
     joined("name", "country", "timezone")),
    ("library", "library", "'library:' || id",
     "coalesce(source_filename, path)",
     joined("source_filename", "airline", "type_code", "asset_type")),
]


def check(ok, message):
    if not ok:
        sys.exit(f"error: {message}")


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def adapt(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dict, list)):
        return dumps(value)
    return value


def insert(db, table, columns, rows):
    sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})"
    db.executemany(sql, ([adapt(row.get(column)) for column in columns] for row in rows))


def read_verified(card, entry, label):
    """Read a file listed in a manifest and check its size and sha256."""
    data = (card / entry["path"]).read_bytes()
    check(len(data) == entry["bytes"], f"{label}: {len(data)} bytes, manifest says {entry['bytes']}")
    check(hashlib.sha256(data).hexdigest() == entry["sha256"], f"{label}: sha256 mismatch")
    return data


def jsonl(data):
    return [json.loads(line) for line in data.split(b"\n") if line.strip()]


def mime_of(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "application/octet-stream"


def store_asset(db, blob, width=None, height=None):
    """Store image bytes once, keyed by sha256, and return that sha256."""
    digest = hashlib.sha256(blob).hexdigest()
    db.execute(
        "INSERT OR IGNORE INTO assets (sha256, mime, width, height, bytes, data) VALUES (?, ?, ?, ?, ?, ?)",
        (digest, mime_of(blob), width, height, len(blob), sqlite3.Binary(blob)),
    )
    return digest


def load_meta(db, card, catalog, library):
    values = {
        "format": catalog["format"],
        "schema": catalog["schema"],
        "version": catalog["version"],
        "revision": catalog["revision"],
        "sequence": catalog["sequence"],
        "assets_revision": catalog["assets_revision"],
        "products": catalog["products"],
        "library_mapping_version": library["mapping_version"],
        "source": str(card),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    db.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        ((key, value if isinstance(value, str) else dumps(value)) for key, value in values.items()),
    )


def load_aircraft(db, rows):
    def records():
        for row in rows:
            type_data = row.get("type_data") or {}
            yield {
                **row,
                "description_en": type_data.get("description_en"),
                "description_de": type_data.get("description_de"),
                "raw": dumps(row),
            }

    insert(db, "aircraft", AIRCRAFT_COLUMNS, records())


def load_airlines(db, rows):
    insert(db, "airlines", AIRLINE_COLUMNS, ({**row, "raw": dumps(row)} for row in rows))


def load_aliases(db, rows):
    pairs = []
    for row in rows:
        scheme, _, code = row["key"].partition(":")
        for airline_key in row["ids"]:
            pairs.append({"alias_key": row["key"], "scheme": scheme, "code": code, "airline_key": airline_key})
    insert(db, "airline_aliases", ["alias_key", "scheme", "code", "airline_key"], pairs)


def load_registrations(db, rows):
    insert(
        db,
        "registrations",
        REGISTRATION_COLUMNS,
        ({**row, "aircraft_key": row["type"] or None, "airline_key": row["airline"] or None,
          "raw": dumps(row)} for row in rows),
    )


def load_places(db, data):
    fields = ("name", "country", "latitude", "longitude", "timezone")
    rows = []
    for number, values in enumerate(json.loads(gzip.decompress(data)), start=1):
        place = dict(zip(fields, values))
        rows.append({**place, "id": number, "raw": dumps(place)})
    insert(db, "places", ["id", *fields, "raw"], rows)


def load_airports(db, data):
    check(data[:4] == AIRPORT_MAGIC, "airports.bin: unexpected magic")
    _, count, record_size, blob_start = AIRPORT_HEADER.unpack_from(data, 0)
    check(record_size == AIRPORT_RECORD.size, "airports.bin: unexpected record size")
    check(blob_start == AIRPORT_HEADER.size + count * record_size, "airports.bin: unexpected layout")

    def blob_at(offset, size, digest_hex, label):
        blob = data[offset:offset + size]
        check(hashlib.sha256(blob).hexdigest() == digest_hex, f"airports.bin: bad sha256 for {label}")
        return blob

    airports, runways, images = [], [], []
    for index in range(count):
        number, _lookup, offset, size, _kind, digest = AIRPORT_RECORD.unpack_from(
            data, AIRPORT_HEADER.size + index * record_size)
        blob = data[offset:offset + size]
        check(hashlib.sha256(blob).digest() == digest, f"airports.bin: bad sha256 for record {number}")
        airport = json.loads(blob)
        check(airport["id"] == f"oa:{number}", f"airports.bin: id mismatch for record {number}")
        airports.append({**airport, "id": number, "oa_id": airport["id"], "raw": blob.decode("utf-8")})

        for runway in airport.get("runways") or []:
            runways.append({**runway, "airport_id": number, "ends": "/".join(runway.get("ends") or [])})

        logo = airport.get("logo")
        if logo:
            sha = store_asset(db, blob_at(logo["offset"], logo["bytes"], logo["sha256"], f"logo of {number}"),
                              logo.get("width"), logo.get("height"))
            images.append({"airport_id": number, "role": "logo", "sha256": sha,
                           "width": logo.get("width"), "height": logo.get("height")})

        maps = airport.get("maps") or {}
        for asset in maps.get("assets") or []:
            sha = store_asset(db, blob_at(asset["offset"], asset["bytes"], asset["sha256"], f"map of {number}"),
                              asset.get("width"), asset.get("height"))
            details = {"variant": maps.get("variant"), "version": maps.get("version"),
                       **{k: v for k, v in asset.items()
                          if k not in ("offset", "bytes", "sha256", "width", "height")}}
            images.append({"airport_id": number, "role": "map", "sha256": sha,
                           "width": asset.get("width"), "height": asset.get("height"), "details": details})

    insert(db, "airports", AIRPORT_COLUMNS, airports)
    insert(db, "runways", ["airport_id", "ends", "length_m", "width_m", "surface", "lighted", "closed"], runways)
    insert(db, "airport_images", ["airport_id", "role", "sha256", "width", "height", "details"], images)


def load_library(db, card, index_entry):
    rows = jsonl(read_verified(card, index_entry, "library/index.jsonl"))
    check(len(rows) == index_entry["entries"], "library index: row count differs from manifest")
    records = []
    for number, row in enumerate(rows, start=1):
        blob = (card / row["path"]).read_bytes()
        check(hashlib.sha256(blob).hexdigest() == row["sha256"], f"library image {row['path']}: sha256 mismatch")
        store_asset(db, blob, row.get("width"), row.get("height"))
        records.append({**row, "id": number, "type_code": row.get("type"), "raw": dumps(row)})
    insert(db, "library", LIBRARY_COLUMNS, records)


def index_search(db):
    for kind, table, ref, title, body in SEARCH_SOURCES:
        db.execute(
            f"INSERT INTO search (kind, ref, title, body) "
            f"SELECT '{kind}', {ref}, {title}, {body} FROM {table}"
        )


def main():
    parser = argparse.ArgumentParser(description="Convert a Planeslate SD card into a SQLite database.")
    parser.add_argument("card", type=Path, help="SD card root (the folder holding catalog/ and library/)")
    parser.add_argument("-o", "--output", type=Path, default=Path(__file__).resolve().with_name("planeslate.db"),
                        help="database to write (default: planeslate.db next to this script)")
    args = parser.parse_args()

    card = args.card.expanduser().resolve()
    catalog = json.loads((card / "catalog/manifest.json").read_bytes())
    library = json.loads((card / "library/manifest.json").read_bytes())
    check(catalog.get("format") == "planeslate-catalog-v1", "catalog/manifest.json: unexpected format")
    tables = catalog["tables"]

    def table_rows(name):
        entry = tables[name]
        rows = jsonl(read_verified(card, entry["data"], f"catalog/{name}"))
        check(len(rows) == entry["entries"], f"{name}: {len(rows)} rows, manifest says {entry['entries']}")
        return rows

    output = args.output.expanduser().resolve()
    temp = output.with_name(output.name + ".tmp")
    temp.unlink(missing_ok=True)

    print(f"reading {card}")
    db = sqlite3.connect(temp)
    db.execute("PRAGMA synchronous = OFF")
    db.executescript(SCHEMA)
    load_meta(db, card, catalog, library)
    load_aircraft(db, table_rows("aircraft"))
    load_airlines(db, table_rows("airlines"))
    load_aliases(db, table_rows("aliases"))
    load_registrations(db, table_rows("registrations"))
    load_airports(db, read_verified(card, catalog["airports"], "catalog/airports.bin"))
    load_places(db, read_verified(card, catalog["places"], "catalog/cities.json.gz"))
    load_library(db, card, library["index"])
    index_search(db)
    db.commit()

    for table in ("airports", "runways", "airport_images", "places", "aircraft", "airlines",
                  "airline_aliases", "registrations", "library", "assets"):
        print(f"  {table:<16} {db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:>8}")
    db.close()

    os.replace(temp, output)
    print(f"wrote {output} ({output.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
