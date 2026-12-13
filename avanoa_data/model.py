"""Turn the raw card records into clean rows for every table in schema.sql.

The result is a Dataset: rows per table (in insert order, sorted for stable output), the
image files to export (as Assets, read lazily), and a report of anything that was skipped.
"""

import hashlib
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .card import Card, mime_of, png_size, sha256_hex

DATASET_SCHEMA_VERSION = "1"

# Insert order respects foreign keys. Column order matches schema.sql (a test checks this).
COLUMNS = {
    "dataset_release": ["key", "value"],
    "countries": ["code", "name"],
    "assets": ["path", "sha256", "mime", "width", "height", "bytes"],
    "airlines": [
        "key", "icao", "iata", "callsign", "name", "full_name", "display_name", "short_name",
        "short_description", "special_description", "country_code", "registered_in", "is_military",
        "is_corporate", "icao_ambiguous", "registration_assignment_required", "description_en",
        "description_de", "wikipedia_en", "wikipedia_de", "updated_at", "sources",
    ],
    "airline_iata_codes": ["code", "airline_key"],
    "alliances": ["id", "name", "alliance_type", "description_en", "description_de", "wikipedia_en",
                  "wikipedia_de", "logo_path"],
    "alliance_members": ["alliance_id", "airline_key", "alliance_type"],
    "aircraft_types": [
        "icao", "iata", "manufacturer", "model", "name", "livery_name", "category", "engine_count",
        "engine_type", "wake_category", "radar_symbol", "service_role", "length_m", "height_m",
        "wingspan_m", "mtow_kg", "range_km", "range_kind", "typical_seats", "variant_notes",
        "description_en", "description_de", "wikipedia_url", "radar_shape", "sources", "wikipedia",
    ],
    "registrations": [
        "key", "registration", "aircraft_type", "airline_key", "operator", "service_role",
        "assignment_confirmed", "livery_filename", "special_name", "special_short_name",
        "special_short_description", "special_description", "special_categories",
    ],
    "airports": [
        "id", "ident", "icao", "iata", "name", "city", "country_code", "latitude", "longitude",
        "elevation_m", "type", "scheduled_service", "passengers", "passengers_year", "gates", "website",
        "wikipedia_url", "description_en", "description_de",
    ],
    "runways": ["airport_id", "seq", "ends", "length_m", "width_m", "surface", "lighted", "closed"],
    "places": ["id", "name", "country_code", "latitude", "longitude", "timezone"],
    "airline_assets": ["asset_path", "airline_key", "role", "aircraft_type", "variant"],
    "aircraft_type_assets": ["asset_path", "aircraft_type", "role"],
    "registration_assets": ["registration_key", "asset_path", "role"],
    "airport_assets": ["asset_path", "airport_id", "role", "details"],
}

# Primary-key columns per table, used to sort rows so every build writes identical SQL.
SORT_KEYS = {
    "dataset_release": ["key"], "countries": ["code"], "assets": ["path"], "airlines": ["key"],
    "airline_iata_codes": ["code", "airline_key"], "alliances": ["id"],
    "alliance_members": ["alliance_id", "airline_key"], "aircraft_types": ["icao"],
    "registrations": ["key"], "airports": ["id"], "runways": ["airport_id", "seq"], "places": ["id"],
    "airline_assets": ["asset_path"], "aircraft_type_assets": ["asset_path"],
    "registration_assets": ["registration_key", "asset_path"], "airport_assets": ["asset_path"],
}

# Country codes that appear only in the places list, so the airports data has no name for them.
EXTRA_COUNTRY_NAMES = {
    "AX": "Åland Islands",
    "PN": "Pitcairn Islands",
    "SJ": "Svalbard and Jan Mayen",
    "TK": "Tokelau",
}


class Json:
    """Marks a value to be stored in a JSON column."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


@dataclass
class Asset:
    """One image file to ship. Exactly one of load or source says where its bytes come from."""

    path: str
    sha256: str
    mime: str
    width: Optional[int]
    height: Optional[int]
    bytes: int
    load: Optional[Callable[[], bytes]] = None
    source: Optional[Path] = None  # a file whose bytes are the asset (checked when exported)
    source_name: Optional[str] = None  # the original file name on the card, e.g. B747-8F_Lufthansa.png

    def data(self):
        if self.load is not None:
            return self.load()
        return self.source.read_bytes()

    def row(self):
        return {"path": self.path, "sha256": self.sha256, "mime": self.mime, "width": self.width,
                "height": self.height, "bytes": self.bytes}


@dataclass
class Dataset:
    tables: dict = field(default_factory=lambda: {name: [] for name in COLUMNS})
    assets: dict = field(default_factory=dict)  # path -> Asset
    report: list = field(default_factory=list)

    def add(self, table, **values):
        missing = set(COLUMNS[table]) - set(values)
        extra = set(values) - set(COLUMNS[table])
        if missing or extra:
            raise ValueError(f"{table}: missing {sorted(missing)}, unexpected {sorted(extra)}")
        self.tables[table].append(values)

    def add_asset(self, asset):
        existing = self.assets.get(asset.path)
        if existing is not None and existing.sha256 != asset.sha256:
            raise ValueError(f"two different images want the path {asset.path}")
        self.assets[asset.path] = asset

    def warn(self, kind, detail):
        self.report.append({"kind": kind, "detail": detail})

    def finish(self):
        """Fill the assets table from the registered assets and sort every table."""
        self.tables["assets"] = [asset.row() for asset in self.assets.values()]
        for table, keys in SORT_KEYS.items():
            self.tables[table].sort(key=lambda row: tuple(_sortable(row[k]) for k in keys))
        self.report.sort(key=lambda item: (item["kind"], str(item["detail"])))
        return self


def _sortable(value):
    return (0, value) if isinstance(value, (int, float)) else (1, str(value))


# -- small cleaners ------------------------------------------------------------------------

def text(value):
    """Strings with content, else None (the source uses '' for missing values)."""
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def code(value):
    value = text(value)
    return value.upper() if value else None


def number(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"expected a number, got {value!r}")
    if isinstance(value, (int, float)):
        return value
    value = str(value).strip()
    return float(value) if "." in value else int(value)


def integer(value):
    value = number(value)
    return None if value is None else int(value)


def json_or_none(value):
    return Json(value) if value not in (None, {}, [], "") else None


def path_key(key):
    """Airline keys as path segments: named:<uuid> becomes named-<uuid>."""
    return key.replace(":", "-")


def slug(name):
    """An ASCII, URL-safe file name: 'AW109_Bundesamt für X.png' -> 'AW109_Bundesamt-fur-X'."""
    stem = Path(name).stem
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9_.-]+", "-", ascii_stem))
    return cleaned.strip("-.") or hashlib.sha1(name.encode()).hexdigest()[:12]


# -- the build -----------------------------------------------------------------------------

def build(card: Card) -> Dataset:
    ds = Dataset()
    _release(ds, card)
    airline_keys = _airlines(ds, card)
    _countries(ds, card)
    _iata_codes(ds, card, airline_keys)
    _alliances(ds, card, airline_keys)
    type_keys = _aircraft(ds, card)
    registration_keys = _registrations(ds, card, airline_keys, type_keys)
    _airports(ds, card)
    _places(ds, card)
    _library(ds, card, airline_keys, type_keys, registration_keys)
    return ds


def _release(ds, card):
    values = {
        "dataset_schema": DATASET_SCHEMA_VERSION,
        "source_format": card.catalog["format"],
        "source_version": card.catalog["version"],
        "source_revision": card.catalog["revision"],
        "source_sequence": card.catalog["sequence"],
        "source_assets_revision": card.catalog["assets_revision"],
        "source_library_mapping": card.library["mapping_version"],
        "source_catalog_manifest_sha256": sha256_hex((card.root / "catalog/manifest.json").read_bytes()),
        "source_library_manifest_sha256": sha256_hex((card.root / "library/manifest.json").read_bytes()),
    }
    for key, value in values.items():
        ds.add("dataset_release", key=key, value=str(value))


def _airlines(ds, card):
    keys = set()
    for row in card.airline_rows:
        special = row.get("special_text") or {}
        ds.add(
            "airlines",
            key=row["key"],
            icao=code(row.get("icao")),
            iata=code(row.get("iata")),
            callsign=text(row.get("callsign")),
            name=text(row.get("airline_name")),
            full_name=text(row.get("full_name")),
            display_name=text(special.get("display_name")),
            short_name=text(special.get("short_name")),
            short_description=text(special.get("short_description")),
            special_description=text(special.get("description")),
            country_code=code(row.get("country_code")),
            registered_in=text(row.get("registered_in")),
            is_military=bool(row.get("military")),
            is_corporate=bool(row.get("corporate")),
            icao_ambiguous=bool(row.get("icao_ambiguous")),
            registration_assignment_required=bool(row.get("registration_assignment_required")),
            description_en=text(row.get("description_en")),
            description_de=text(row.get("description_de")),
            wikipedia_en=text(row.get("wikipedia_url_en")),
            wikipedia_de=text(row.get("wikipedia_url_de")),
            updated_at=text(row.get("updated_at")),
            sources=json_or_none(row.get("sources")),
        )
        keys.add(row["key"])
    return keys


def _countries(ds, card):
    names = {}
    for airport in card.airports:
        country = code(airport.doc.get("country"))
        if country:
            name = text(airport.doc.get("country_name"))
            if names.get(country) not in (None, name):
                ds.warn("country_name_conflict", {"code": country, "names": [names[country], name]})
            names.setdefault(country, name)
    used = {code(place[1]) for place in card.place_rows}
    used |= {row["country_code"] for row in ds.tables["airlines"]}
    for country in sorted(c for c in used if c and c not in names):
        names[country] = EXTRA_COUNTRY_NAMES.get(country)
        if names[country] is None:
            ds.warn("country_without_name", country)
    for country, name in names.items():
        ds.add("countries", code=country, name=name)


def _iata_codes(ds, card, airline_keys):
    for row in card.alias_rows:
        scheme, _, value = row["key"].partition(":")
        if scheme != "IATA":
            ds.warn("unknown_alias_scheme", row["key"])
            continue
        for airline_key in sorted(set(row["ids"])):
            if airline_key in airline_keys:
                ds.add("airline_iata_codes", code=value, airline_key=airline_key)
            else:
                ds.warn("alias_unknown_airline", {"alias": row["key"], "airline": airline_key})


def _alliances(ds, card, airline_keys):
    doc = card.alliances
    alliance_ids = set()
    for record in doc["records"]:
        logo_path = None
        logo = card.alliance_logo(record)
        if logo:
            logo_path = f"alliances/{record['id']}.png"
            ds.add_asset(_memory_asset(logo_path, logo))
        ds.add(
            "alliances",
            id=record["id"],
            name=record["name"],
            alliance_type=record["alliance_type"],
            description_en=text(record.get("description_en")),
            description_de=text(record.get("description_de")),
            wikipedia_en=text(record.get("wikipedia_en")),
            wikipedia_de=text(record.get("wikipedia_de")),
            logo_path=logo_path,
        )
        alliance_ids.add(record["id"])
    seen = set()
    for member in doc.get("typed_memberships", []) + doc.get("memberships", []):
        pair = (member["alliance_id"], member["airline_id"])
        if pair in seen:
            continue
        seen.add(pair)
        if member["airline_id"] not in airline_keys or member["alliance_id"] not in alliance_ids:
            ds.warn("alliance_member_unknown", member)
            continue
        ds.add("alliance_members", alliance_id=pair[0], airline_key=pair[1],
               alliance_type=member.get("alliance_type") or "passenger")


def _aircraft(ds, card):
    keys = set()
    for row in card.aircraft_rows:
        data = row.get("type_data") or {}
        if row["key"] != row["icao"]:
            ds.warn("aircraft_key_not_icao", row["key"])
        ds.add(
            "aircraft_types",
            icao=row["key"],
            iata=code(row.get("iata_type")),
            manufacturer=text(row.get("manufacturer")),
            model=text(row.get("model")),
            name=text(row.get("planeslate_name")),
            livery_name=text(row.get("livery_name")),
            category=text(row.get("aircraft_type")),
            engine_count=integer(row.get("engine_count")),
            engine_type=text(row.get("engine_type")),
            wake_category=code(row.get("wake_turbulence_category")),
            radar_symbol=text(row.get("radar_symbol")),
            service_role=text(row.get("service_role")),
            length_m=number(data.get("length_m")),
            height_m=number(data.get("height_m")),
            wingspan_m=number(data.get("wingspan_m")),
            mtow_kg=number(data.get("mtow_kg")),
            range_km=number(data.get("range_km")),
            range_kind=text(data.get("range_kind")),
            typical_seats=text(data.get("typical_seats")),
            variant_notes=text(data.get("variant_notes")),
            description_en=text(data.get("description_en")),
            description_de=text(data.get("description_de")),
            wikipedia_url=text(data.get("wikipedia_url")),
            radar_shape=json_or_none(row.get("radar_shape")),
            sources=json_or_none(data.get("sources")),
            wikipedia=json_or_none(data.get("wikipedia")),
        )
        keys.add(row["key"])
    return keys


def _registrations(ds, card, airline_keys, type_keys):
    keys = set()
    for row in card.registration_rows:
        aircraft_type = text(row.get("type"))
        if aircraft_type and aircraft_type not in type_keys:
            ds.warn("registration_unknown_type", {"registration": row["key"], "type": aircraft_type})
            aircraft_type = None
        if row["airline"] not in airline_keys:
            ds.warn("registration_unknown_airline", {"registration": row["key"], "airline": row["airline"]})
            continue
        special = row.get("special") or {}
        livery = row.get("livery") or {}
        ds.add(
            "registrations",
            key=row["key"],
            registration=row["registration"],
            aircraft_type=aircraft_type,
            airline_key=row["airline"],
            operator=text(row.get("operator")),
            service_role=text(row.get("service_role")),
            assignment_confirmed=row.get("assignment_confirmed"),
            livery_filename=text(livery.get("filename")),
            special_name=text(special.get("name")),
            special_short_name=text(special.get("short_name")),
            special_short_description=text(special.get("short_description")),
            special_description=text(special.get("description")),
            special_categories=json_or_none(special.get("categories")),
        )
        keys.add(row["key"])
    return keys


def _airports(ds, card):
    for record in card.airports:
        doc, number_ = record.doc, record.number
        ds.add(
            "airports",
            id=number_,
            ident=text(doc.get("ident")),
            icao=code(doc.get("icao")),
            iata=code(doc.get("iata")),
            name=text(doc.get("name")),
            city=text(doc.get("city")),
            country_code=code(doc.get("country")),
            latitude=number(doc.get("latitude")),
            longitude=number(doc.get("longitude")),
            elevation_m=number(doc.get("elevation_m")),
            type=text(doc.get("type")),
            scheduled_service=bool(doc.get("scheduled_service")),
            passengers=integer(doc.get("passengers")),
            passengers_year=integer(doc.get("passengers_year")),
            gates=integer(doc.get("gates")),
            website=text(doc.get("website")),
            wikipedia_url=text(doc.get("wikipedia_url")),
            description_en=text(doc.get("description_en")),
            description_de=text(doc.get("description_de") or doc.get("description")),
        )
        for seq, runway in enumerate(doc.get("runways") or [], start=1):
            ds.add(
                "runways",
                airport_id=number_,
                seq=seq,
                ends="/".join(runway.get("ends") or []) or None,
                length_m=number(runway.get("length_m")),
                width_m=number(runway.get("width_m")),
                surface=text(runway.get("surface")),
                lighted=runway.get("lighted"),
                closed=runway.get("closed"),
            )
        logo = doc.get("logo")
        if logo:
            path = f"airports/{number_}/logo.png"
            ds.add_asset(_airport_asset(card, path, logo, f"logo of airport {number_}"))
            ds.add("airport_assets", asset_path=path, airport_id=number_, role="logo", details=None)
        maps = doc.get("maps") or {}
        for index, ref in enumerate(maps.get("assets") or [], start=1):
            path = f"airports/{number_}/map-{index}.png"
            ds.add_asset(_airport_asset(card, path, ref, f"map of airport {number_}"))
            details = {key: value for key, value in ref.items()
                       if key not in ("offset", "bytes", "sha256", "width", "height")}
            details.update({"variant": maps.get("variant"), "version": maps.get("version")})
            ds.add("airport_assets", asset_path=path, airport_id=number_, role="map", details=Json(details))


def _places(ds, card):
    for number_, (name, country, latitude, longitude, timezone) in enumerate(card.place_rows, start=1):
        ds.add("places", id=number_, name=name, country_code=code(country), latitude=latitude,
               longitude=longitude, timezone=text(timezone))


def _library(ds, card, airline_keys, type_keys, registration_keys):
    by_icao = {row["icao"]: row["key"] for row in ds.tables["airlines"] if row["icao"]}
    paths_by_filename = defaultdict(set)  # (source_filename, type) and source_filename -> asset paths
    reg_pattern = re.compile(r"_REG-(.+)\.png$")

    for row in card.library_rows:
        airline = row["airline"]
        kind = row.get("type")
        source_name = row.get("source_filename")

        if airline == "*":
            airline_key = None
        elif airline in airline_keys:
            airline_key = airline
        elif airline in by_icao:
            airline_key = by_icao[airline]
        else:
            ds.warn("library_unknown_airline", {"airline": airline, "type": kind, "path": row["path"]})
            continue

        if row.get("asset_type") == "registration_livery":
            path = f"liveries/special/{slug(source_name)}.png"
            ds.add_asset(_library_asset(card, path, row))
            match = reg_pattern.search(source_name or "")
            if match and match.group(1) in registration_keys:
                ds.add("registration_assets", registration_key=match.group(1), asset_path=path, role="livery")
        elif kind in ("LOGO", "TAIL"):
            if airline_key is None:
                ds.warn("library_generic_logo", row["path"])
                continue
            path = f"airlines/{path_key(airline_key)}/{kind.lower()}.png"
            ds.add_asset(_library_asset(card, path, row))
            ds.add("airline_assets", asset_path=path, airline_key=airline_key, role=kind.lower(),
                   aircraft_type=None, variant=None)
        elif airline_key is None:
            if kind not in type_keys:
                ds.warn("library_unknown_type", {"type": kind, "path": row["path"], "file": source_name})
                continue
            path = f"aircraft/{kind}/generic.png"
            ds.add_asset(_library_asset(card, path, row))
            ds.add("aircraft_type_assets", asset_path=path, aircraft_type=kind, role="generic_livery")
        else:
            aircraft_type = kind if kind in type_keys else None
            if aircraft_type is None:
                ds.warn("library_unknown_type", {"type": kind, "path": row["path"], "file": source_name})
            path = f"airlines/{path_key(airline_key)}/liveries/{kind}.png"
            ds.add_asset(_library_asset(card, path, row))
            ds.add("airline_assets", asset_path=path, airline_key=airline_key, role="livery",
                   aircraft_type=aircraft_type, variant=None)

        if source_name:
            paths_by_filename[(source_name, kind)].add(path)
            paths_by_filename[source_name].add(path)

    # Registrations name the livery file they wear; link them to the exported copy of it.
    linked = {(row["registration_key"], row["asset_path"]) for row in ds.tables["registration_assets"]}
    for reg in ds.tables["registrations"]:
        filename = reg["livery_filename"]
        if not filename:
            continue
        paths = paths_by_filename.get((filename, reg["aircraft_type"])) or paths_by_filename.get(filename)
        if not paths:
            ds.warn("registration_livery_missing", {"registration": reg["key"], "file": filename})
            continue
        for path in sorted(paths)[:1]:
            if (reg["key"], path) not in linked:
                linked.add((reg["key"], path))
                ds.add("registration_assets", registration_key=reg["key"], asset_path=path, role="livery")


def _library_asset(card, path, row):
    data_path = card.root / row["path"]
    return Asset(path=path, sha256=row["sha256"], mime="image/png", width=row.get("width"),
                 height=row.get("height"), bytes=row["bytes"], source=data_path,
                 source_name=row.get("source_filename"))


def _airport_asset(card, path, ref, label):
    return Asset(path=path, sha256=ref["sha256"], mime="image/png", width=ref.get("width"),
                 height=ref.get("height"), bytes=ref["bytes"],
                 load=lambda: card.airport_blob(ref, label))


def _memory_asset(path, data):
    width, height = png_size(data)
    return Asset(path=path, sha256=sha256_hex(data), mime=mime_of(data), width=width, height=height,
                 bytes=len(data), load=lambda: data)
