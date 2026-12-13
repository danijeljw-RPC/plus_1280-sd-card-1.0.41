"""Read a Planeslate SD card copy (source/{version}/ in this repo), checking every file against its manifest.

Nothing here interprets the data; it only gets the raw records out of the card's files:
JSONL tables, the binary airports file, the gzip'd places list, the library image index,
and the alliance data that is hidden inside airlines.jsonl.
"""

import base64
import gzip
import hashlib
import json
import re
import struct
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


class CardError(Exception):
    """The card copy is incomplete, corrupt, or in a format this reader does not know."""


def check(ok, message):
    if not ok:
        raise CardError(message)


# airports.bin: a 16-byte header, then fixed 64-byte index records, then the blobs they point at
# (one JSON document per airport, plus the PNG logos and maps those documents reference).
AIRPORT_MAGIC = b"PSA3"
AIRPORT_HEADER = struct.Struct("<4sIII")  # magic, record count, record size, blob start
AIRPORT_RECORD = struct.Struct("<IQIII32s8x")  # id, lookup key, offset, size, kind, sha256, padding

# The alliance list is stored as a JSON document cut into chunks, one per fake airline row.
ALLIANCE_CHUNK_PREFIX = "named:__planeslate_alliances_"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_size(data):
    """(width, height) from a PNG's IHDR chunk, or (None, None) if it is not a PNG."""
    if data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        return None, None
    return struct.unpack(">II", data[16:24])


def mime_of(data):
    if data[:8] == PNG_SIGNATURE:
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def parse_jsonl(data):
    return [json.loads(line) for line in data.split(b"\n") if line.strip()]


@dataclass(frozen=True)
class AirportRecord:
    number: int
    doc: dict


VERSION_NAME = re.compile(r"\d+(\.\d+)*")


def version_key(name):
    """'1.0.41' -> (1, 0, 41), so 1.0.100 sorts after 1.0.41; None for names that are not versions."""
    return tuple(int(part) for part in name.split(".")) if VERSION_NAME.fullmatch(name) else None


def source_versions(source_dir):
    """The version folders in source_dir (e.g. source/1.0.41), lowest first."""
    source_dir = Path(source_dir)
    found = [p for p in source_dir.iterdir() if p.is_dir() and version_key(p.name)] if source_dir.is_dir() else []
    return sorted(found, key=lambda p: version_key(p.name))


def latest_source(source_dir):
    """The highest version folder in source_dir."""
    versions = source_versions(source_dir)
    check(versions, f"no version folders (like 1.0.41) in {source_dir}")
    return versions[-1]


class Card:
    """One card generation (e.g. 1.0.41), rooted at the folder that holds catalog/ and library/.

    When that folder is named like a version (source/1.0.41), both manifests must say the same version.
    """

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.catalog = self._manifest("catalog/manifest.json")
        self.library = self._manifest("library/manifest.json")
        check(self.catalog.get("format") == "planeslate-catalog-v1",
              f"catalog/manifest.json: unknown format {self.catalog.get('format')!r}")
        check(self.catalog.get("schema") == 1, "catalog/manifest.json: unknown schema")
        check(self.library.get("schema") == 1, "library/manifest.json: unknown schema")
        check(self.library.get("version") == self.catalog.get("version"),
              f"catalog is version {self.catalog.get('version')} but library is {self.library.get('version')}")
        if version_key(self.root.name):
            check(self.root.name == self.catalog.get("version"),
                  f"folder {self.root.name} holds card version {self.catalog.get('version')}: "
                  f"rename the folder to match")

    def _manifest(self, relative):
        path = self.root / relative
        check(path.is_file(), f"{relative} not found under {self.root}")
        return json.loads(path.read_bytes())

    @property
    def version(self):
        return self.catalog["version"]

    def read_verified(self, entry, label):
        """Read a file a manifest lists, and check its size and sha256."""
        path = self.root / entry["path"]
        check(path.is_file(), f"{label}: missing file {entry['path']}")
        data = path.read_bytes()
        check(len(data) == entry["bytes"], f"{label}: {len(data)} bytes, manifest says {entry['bytes']}")
        check(sha256_hex(data) == entry["sha256"], f"{label}: sha256 does not match the manifest")
        return data

    def table(self, name):
        entry = self.catalog["tables"][name]
        rows = parse_jsonl(self.read_verified(entry["data"], f"catalog table {name}"))
        check(len(rows) == entry["entries"], f"{name}: {len(rows)} rows, manifest says {entry['entries']}")
        return rows

    # -- catalog tables -------------------------------------------------------------------

    @cached_property
    def airline_rows(self):
        """Real airline rows only; the alliance chunk rows are taken out (see alliances)."""
        return [row for row in self._all_airline_rows if not row["key"].startswith(ALLIANCE_CHUNK_PREFIX)]

    @cached_property
    def _all_airline_rows(self):
        return self.table("airlines")

    @cached_property
    def alliances(self):
        """The alliance document: records (alliances) and typed_memberships (airline links)."""
        chunks = sorted((row for row in self._all_airline_rows if row["key"].startswith(ALLIANCE_CHUNK_PREFIX)),
                        key=lambda row: row["key"])
        check(chunks, "airlines: no alliance chunks found")
        data = "".join(row["alliance_chunk"] for row in chunks).encode("utf-8")
        entry = self.catalog["alliances"]
        check(len(data) == entry["bytes"], "alliances: joined chunks have the wrong size")
        check(sha256_hex(data) == entry["sha256"], "alliances: joined chunks do not match the manifest sha256")
        doc = json.loads(data)
        check(doc.get("schema") == 1, "alliances: unknown schema")
        return doc

    @staticmethod
    def alliance_logo(record):
        """PNG bytes of an alliance logo, or None."""
        return base64.b64decode(record["logo"]) if record.get("logo") else None

    @cached_property
    def aircraft_rows(self):
        return self.table("aircraft")

    @cached_property
    def alias_rows(self):
        return self.table("aliases")

    @cached_property
    def registration_rows(self):
        return self.table("registrations")

    @cached_property
    def place_rows(self):
        data = self.read_verified(self.catalog["places"], "catalog places")
        return json.loads(gzip.decompress(data))

    # -- airports.bin ---------------------------------------------------------------------

    @cached_property
    def _airports_data(self):
        return self.read_verified(self.catalog["airports"], "catalog airports")

    @cached_property
    def airports(self):
        """Every airport as an AirportRecord, in file order, each JSON document hash-checked."""
        data = self._airports_data
        magic, count, record_size, blob_start = AIRPORT_HEADER.unpack_from(data, 0)
        check(magic == AIRPORT_MAGIC, "airports.bin: unexpected magic")
        check(record_size == AIRPORT_RECORD.size, "airports.bin: unexpected record size")
        check(blob_start == AIRPORT_HEADER.size + count * record_size, "airports.bin: unexpected layout")
        records = []
        for index in range(count):
            number, _lookup, offset, size, _kind, digest = AIRPORT_RECORD.unpack_from(
                data, AIRPORT_HEADER.size + index * record_size)
            blob = data[offset:offset + size]
            check(hashlib.sha256(blob).digest() == digest, f"airports.bin: bad sha256 for record {number}")
            doc = json.loads(blob)
            check(doc.get("id") == f"oa:{number}", f"airports.bin: id mismatch for record {number}")
            records.append(AirportRecord(number, doc))
        return records

    def airport_blob(self, ref, label):
        """Bytes of a logo or map an airport document points at ({offset, bytes, sha256})."""
        blob = self._airports_data[ref["offset"]:ref["offset"] + ref["bytes"]]
        check(len(blob) == ref["bytes"] and sha256_hex(blob) == ref["sha256"], f"airports.bin: bad {label}")
        return blob

    # -- library images -------------------------------------------------------------------

    @cached_property
    def library_rows(self):
        entry = self.library["index"]
        rows = parse_jsonl(self.read_verified(entry, "library index"))
        check(len(rows) == entry["entries"], "library index: row count differs from the manifest")
        return rows

    def library_image(self, row):
        """Bytes of one library image, checked against the index's sha256."""
        data = (self.root / row["path"]).read_bytes()
        check(len(data) == row["bytes"] and sha256_hex(data) == row["sha256"],
              f"library image {row['path']}: does not match the index")
        return data
