"""Copy every image in a Dataset to disk under readable paths, checking each one's sha256."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .card import CardError, mime_of, sha256_hex


def export(dataset, assets_dir, jobs=8):
    """Write each asset to assets_dir/<path>; files already there with the right hash are kept."""
    assets_dir = Path(assets_dir)

    def write(asset):
        target = assets_dir / asset.path
        if target.is_file() and target.stat().st_size == asset.bytes and sha256_hex(target.read_bytes()) == asset.sha256:
            return False
        data = asset.data()
        if len(data) != asset.bytes or sha256_hex(data) != asset.sha256:
            raise CardError(f"{asset.path}: image bytes do not match their recorded sha256")
        if mime_of(data) != asset.mime:
            raise CardError(f"{asset.path}: expected {asset.mime}, found {mime_of(data)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(data)
        os.replace(temp, target)
        return True

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        written = sum(pool.map(write, dataset.assets.values()))
    return written


def write_manifest(path, release, files, base_dir, dataset=None, assets_prefix="assets/"):
    """A JSON list of every shipped file with its size and sha256, for apps to import from.

    files are hashed here; the dataset's images (if given) use the hashes already recorded.
    """
    base_dir = Path(base_dir)
    entries = []
    for file in sorted(files):
        data = Path(file).read_bytes()
        entries.append({"path": Path(file).relative_to(base_dir).as_posix(), "bytes": len(data),
                        "sha256": sha256_hex(data)})
    if dataset is not None:
        entries += [{"path": assets_prefix + asset.path, "bytes": asset.bytes, "sha256": asset.sha256}
                    for asset in sorted(dataset.assets.values(), key=lambda a: a.path)]
    Path(path).write_text(json.dumps({"release": release, "files": entries}, indent=1, ensure_ascii=False) + "\n",
                          encoding="utf-8")
