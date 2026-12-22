"""Verify local public references against the April FY2022 release."""

import hashlib
import json
from pathlib import Path

HASHES = json.loads(Path(__file__).with_name("fy2022.json").read_bytes())


def pinned(root, name):
    path = Path(root).resolve() / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != HASHES[name]:
        raise ValueError("FY2022 reference mismatch for " + name)
    return path


def install(root):
    """Optional one-time download of public files. Never replace local data."""
    import os
    import shutil
    import tempfile
    from urllib.parse import quote
    from urllib.request import urlopen

    base = "https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/ICD10CM/2022/"
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for name, digest in HASHES.items():
        dest = root / name
        if not dest.exists():
            with tempfile.NamedTemporaryFile(dir=root) as tmp:
                with urlopen(base + quote(name), timeout=120) as src:
                    shutil.copyfileobj(src, tmp)
                tmp.flush()
                if hashlib.sha256(Path(tmp.name).read_bytes()).hexdigest() != digest:
                    raise ValueError("Unexpected CDC file for " + name)
                os.link(tmp.name, dest)
        pinned(root, name)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--fetch", action="store_true", help="Download missing public files from CDC")
    args = parser.parse_args()
    if args.fetch:
        install(args.assets)
    for name in HASHES:
        print("OK", pinned(args.assets, name).name)
