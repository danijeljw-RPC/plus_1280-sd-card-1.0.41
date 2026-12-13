"""Command line: python -m avanoa_data build | heroes | verify | sources | counts | counts-sql"""

import argparse
import json
import sys
import time
from pathlib import Path

from . import assets as asset_files
from . import emit, heroes, model
from .card import Card, CardError, latest_source, sha256_hex, source_versions

REPO = Path(__file__).resolve().parent.parent
SOURCE = REPO / "source"


def log(message):
    print(message, file=sys.stderr, flush=True)


def card_root(args):
    """--card if given, else the highest version folder in source/."""
    return Path(args.card) if args.card else latest_source(SOURCE)


def _dataset(args):
    started = time.monotonic()
    card = Card(card_root(args))
    log(f"reading card {card.version} at {card.root}")
    dataset = model.build(card)
    log(f"  read and checked in {time.monotonic() - started:.1f}s")
    return card, dataset


def cmd_build(args):
    out = Path(args.out).resolve()
    card, dataset = _dataset(args)

    if not args.no_heroes:
        jobs, problems = heroes.choose(dataset, heroes.load_overrides(args.overrides),
                                       only=set(args.airline) if args.airline else None)
        for problem in problems:
            dataset.warn("hero_override", problem)
        log(f"rendering heroes for {len(jobs)} airlines")
        started = time.monotonic()
        hero_assets, rows = heroes.render(jobs, Path(args.backgrounds), out / "assets", args.jobs,
                                          logos=args.hero_logos)
        for asset in hero_assets:
            dataset.add_asset(asset)
        for row in rows:
            dataset.add("airline_assets", **row)
        log(f"  {len(hero_assets)} images in {time.monotonic() - started:.1f}s")

    dataset.finish()

    sql_files = emit.write_sql(dataset, out / "sql")
    log(f"wrote SQL to {out / 'sql'}")
    database = emit.build_sqlite(out / "sql", out / "avanoa.sqlite")
    log(f"built {database} ({database.stat().st_size / 1e6:.1f} MB)")

    if not args.no_assets:
        written = asset_files.export(dataset, out / "assets")
        log(f"exported {len(dataset.assets)} images to {out / 'assets'} ({written} new or changed)")

    report = out / "build-report.json"
    report.write_text(json.dumps(dataset.report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    release = {row["key"]: row["value"] for row in dataset.tables["dataset_release"]}
    asset_files.write_manifest(out / "manifest.json", release, [*sql_files, database], out,
                               dataset=None if args.no_assets else dataset)

    for table, count in emit.sqlite_counts(database):
        log(f"  {table:<22} {count:>8}")
    if dataset.report:
        kinds = {}
        for item in dataset.report:
            kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
        log(f"skipped or noted (see {report.name}): " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())))
    return 0


def cmd_heroes(args):
    """Preview heroes for a few airlines without building the database."""
    card, dataset = _dataset(args)
    jobs, problems = heroes.choose(dataset, heroes.load_overrides(args.overrides),
                                   only=set(args.airline) if args.airline else None)
    for problem in problems:
        log(f"warning: {problem}")
    if args.airline:
        missing = set(args.airline) - {job.airline_key for job in jobs}
        if missing:
            log(f"no plane art for: {', '.join(sorted(missing))}")
    if args.limit:
        jobs = jobs[:args.limit]
    out = Path(args.out).resolve()
    heroes.render(jobs, Path(args.backgrounds), out, args.jobs, logos=args.hero_logos)
    for job in jobs:
        log(f"  {job.airline_key:<10} {job.aircraft_type}")
    log(f"rendered {len(jobs)} airlines into {out}")
    if args.contact_sheet:
        sheet = heroes.contact_sheet(out, [job.airline_key for job in jobs], out / "contact-sheet.png")
        log(f"contact sheet: {sheet}")
        if args.hero_logos:
            sheet = heroes.contact_sheet(out, [job.airline_key for job in jobs], out / "contact-sheet-logo.png",
                                         logo=True)
            log(f"contact sheet: {sheet}")
    return 0


def cmd_verify(args):
    """Check every source file and every image against its recorded hash."""
    card, dataset = _dataset(args)
    bad = 0
    for asset in dataset.assets.values():
        data = asset.data()
        if len(data) != asset.bytes or sha256_hex(data) != asset.sha256:
            log(f"bad image: {asset.path}")
            bad += 1
    log(f"checked {len(dataset.assets)} images: {'all good' if not bad else f'{bad} bad'}")
    return 1 if bad else 0


def cmd_sources(args):
    """List the card versions in source/; the build uses the last (highest) one."""
    versions = source_versions(SOURCE)
    for path in versions:
        print(path.name + ("  <- used by build" if path == versions[-1] else ""))
    if not versions:
        log(f"no version folders in {SOURCE}")
    return 0 if versions else 1


def cmd_counts(args):
    for table, count in emit.sqlite_counts(args.database):
        print(f"{table}|{count}")
    return 0


def cmd_counts_sql(args):
    sys.stdout.write(emit.counts_sql())
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m avanoa_data",
                                     description="Build the Avanoa One reference dataset from the card copy.")
    parser.add_argument("--card", help="folder holding catalog/ and library/ "
                        "(default: the highest version in source/, e.g. source/1.0.41)")
    sub = parser.add_subparsers(dest="command", required=True)

    def hero_options(p):
        p.add_argument("--backgrounds", default=str(REPO / "cloud-backgrounds"))
        p.add_argument("--overrides", default=str(REPO / "heroes" / "overrides.toml"))
        p.add_argument("--airline", action="append", metavar="KEY", help="only this airline (repeatable)")
        p.add_argument("--jobs", type=int, default=None, help="worker processes (default: all cores)")
        p.add_argument("--hero-logos", action="store_true",
                       help="also render each hero with the airline's logo in the top right-hand corner")

    p = sub.add_parser("build", help="write SQL, the SQLite database, images and the manifest")
    p.add_argument("--out", default=str(REPO / "dist"))
    p.add_argument("--no-heroes", action="store_true", help="skip rendering hero images")
    p.add_argument("--no-assets", action="store_true", help="skip copying images to disk")
    hero_options(p)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("heroes", help="render hero images for review")
    p.add_argument("--out", default=str(REPO / "dist" / "preview"))
    p.add_argument("--limit", type=int, help="render only the first N airlines")
    p.add_argument("--contact-sheet", action="store_true", help="also write contact-sheet.png")
    hero_options(p)
    p.set_defaults(func=cmd_heroes)

    p = sub.add_parser("verify", help="check every source file and image hash")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("sources", help="list the card versions in source/ and which one is used")
    p.set_defaults(func=cmd_sources)

    p = sub.add_parser("counts", help="print table|rows for a SQLite database")
    p.add_argument("database")
    p.set_defaults(func=cmd_counts)

    p = sub.add_parser("counts-sql", help="print the query that lists table|rows (for psql)")
    p.set_defaults(func=cmd_counts_sql)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CardError as error:
        log(f"error: {error}")
        return 2
