"""Checks on the built dataset. Builds the SQL and SQLite database once per test run (no images).

Uses the highest card version in source/, like the build does; set AVANOA_CARD to test another
card folder. Set AVANOA_DIST to a folder holding a finished build (sql/ and avanoa.sqlite) to test
that instead of building.

Counts are checked against the card's own manifests, so they hold for any card version. The spot
checks (Delta, LAX, A321neo) are real-world facts: if a new card changes them, check the new value
is right and update the test.
"""

import os
import sqlite3
from pathlib import Path

import pytest

from avanoa_data import emit, model
from avanoa_data.card import Card, latest_source

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def card():
    return Card(os.environ.get("AVANOA_CARD") or latest_source(REPO / "source"))


@pytest.fixture(scope="session")
def dataset(card):
    return model.build(card).finish()


@pytest.fixture(scope="session")
def dist(dataset, tmp_path_factory):
    if os.environ.get("AVANOA_DIST"):
        return Path(os.environ["AVANOA_DIST"])
    out = tmp_path_factory.mktemp("dist")
    emit.write_sql(dataset, out / "sql")
    emit.build_sqlite(out / "sql", out / "avanoa.sqlite")
    return out


@pytest.fixture(scope="session")
def db(dist):
    connection = sqlite3.connect(f"file:{dist / 'avanoa.sqlite'}?mode=ro", uri=True)
    yield connection
    connection.close()


def one(db, sql, *params):
    return db.execute(sql, params).fetchone()


def test_schema_columns_match_model(db):
    for table, columns in model.COLUMNS.items():
        actual = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
        assert actual == columns, table


def test_row_counts_match_the_card(db, card):
    tables = card.catalog["tables"]
    alliance_rows = tables["airlines"]["entries"] - len(card.airline_rows)
    assert alliance_rows > 0, "the alliance list is no longer hidden in airlines.jsonl"
    assert one(db, "SELECT COUNT(*) FROM airlines")[0] == tables["airlines"]["entries"] - alliance_rows
    assert one(db, "SELECT COUNT(*) FROM aircraft_types")[0] == tables["aircraft"]["entries"]
    assert one(db, "SELECT COUNT(*) FROM registrations")[0] == tables["registrations"]["entries"]
    assert one(db, "SELECT COUNT(*) FROM airports")[0] == len(card.airports)
    assert one(db, "SELECT COUNT(*) FROM places")[0] == len(card.place_rows)
    assert one(db, "SELECT COUNT(DISTINCT code) FROM airline_iata_codes")[0] == tables["aliases"]["entries"]


def test_every_library_image_is_used_or_reported(dataset, card):
    special = [r for r in card.library_rows if r.get("asset_type") == "registration_livery"]
    # Some special liveries are listed twice (E75L and E75S share one picture), so check each has its file.
    assert all(f"liveries/special/{model.slug(r['source_filename'])}.png" in dataset.assets for r in special)
    linked = (len([r for r in dataset.tables["airline_assets"] if r["role"] not in ("hero", "hero_logo")])
              + len(dataset.tables["aircraft_type_assets"]) + len(special))
    skipped = len([r for r in dataset.report if r["kind"].startswith("library_")])
    assert linked + skipped == len(card.library_rows)


def test_alliances_decode_and_match_the_manifest(card, db):
    doc = card.alliances  # raises if the joined chunks do not match the manifest's sha256
    assert one(db, "SELECT COUNT(*) FROM alliances")[0] == len(doc["records"])
    assert one(db, "SELECT COUNT(*) FROM alliance_members")[0] == len(doc["typed_memberships"])
    assert one(db, "SELECT name FROM alliances WHERE id = 'skyteam'")[0] == "SkyTeam"


def test_foreign_keys_hold(db):
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_delta(db):
    row = one(db, "SELECT iata, name, country_code, is_military FROM airlines WHERE key = 'DAL'")
    assert row == ("DL", "Delta Air Lines", "US", 0)
    assert one(db, "SELECT 1 FROM alliance_members WHERE airline_key = 'DAL' AND alliance_id = 'skyteam'")
    roles = {r[0] for r in db.execute("SELECT role FROM airline_assets WHERE airline_key = 'DAL'")}
    assert {"logo", "tail", "livery"} <= roles
    assert one(db, "SELECT json_extract(sources, '$.en.provider') FROM airlines WHERE key = 'DAL'")[0] == "Wikipedia"


def test_lax(db):
    row = one(db, "SELECT id, icao, gates, country_code, latitude FROM airports WHERE iata = 'LAX'")
    assert row == (3632, "KLAX", 146, "US", 33.942501)
    assert one(db, "SELECT COUNT(*) FROM runways WHERE airport_id = 3632")[0] == 4
    assert one(db, "SELECT asset_path FROM airport_assets WHERE airport_id = 3632")[0] == "airports/3632/logo.png"


def test_a321neo(db):
    assert one(db, "SELECT length_m, engine_count, typical_seats FROM aircraft_types WHERE icao = 'A21N'") == (
        44.51, 2, "180-220")


def test_empty_strings_become_null(db):
    for table, column in [("airlines", "iata"), ("airlines", "country_code"), ("airports", "iata")]:
        assert one(db, f"SELECT COUNT(*) FROM {table} WHERE {column} = ''")[0] == 0


def test_sql_is_identical_between_builds(card, dataset):
    again = model.build(card).finish()
    assert list(emit.data_statements(dataset)) == list(emit.data_statements(again))


def test_postgres_schema_uses_jsonb():
    sql = emit.schema_sql("postgres")
    assert "{{" not in sql and "JSONB" in sql and " JSON," not in sql
