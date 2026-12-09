"""Report static assets committed after their template ``?v=`` cache-buster.

sw.js serves /static/ cache-first (no revalidation) and WhiteNoise sends
max-age=86400, so a file changed without bumping its ``?v=YYYYMMDD`` tag keeps
serving the stale copy indefinitely — pages look unstyled/broken.

Run from the repo root:

    python scripts/check_static_versions.py

Exit code 1 when stale (or missing) refs are found.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SOURCES = [BASE_DIR / "templates", BASE_DIR / "static" / "sw.js"]

TAG_RE = re.compile(r"\{%\s*static\s*'([^']+)'\s*%\}\?v=(\d{8})")
URL_RE = re.compile(r"/static/([A-Za-z0-9_./-]+\.(?:css|js|webmanifest))\?v=(\d{8})")


def iter_source_files():
    for path in SOURCES:
        if path.is_dir():
            yield from path.rglob("*")
        else:
            yield path


def collect_refs():
    refs = {}
    for path in iter_source_files():
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in TAG_RE.finditer(text):
            refs.setdefault(match.group(1), set()).add(match.group(2))
        for match in URL_RE.finditer(text):
            refs.setdefault(match.group(1), set()).add(match.group(2))
    return refs


def last_commit_date(asset):
    result = subprocess.run(
        ["git", "log", "-1", "--format=%cs", "--", str(asset)],
        capture_output=True,
        text=True,
        cwd=BASE_DIR,
    )
    return result.stdout.strip()


def main():
    refs = collect_refs()
    stale = []
    missing = []
    for asset_path, versions in sorted(refs.items()):
        asset = BASE_DIR / "static" / asset_path
        if not asset.exists():
            missing.append(asset_path)
            continue
        committed = last_commit_date(asset)
        if committed and committed.replace("-", "") > max(versions):
            stale.append((asset_path, max(versions), committed))

    print(f"{len(refs)} versioned static refs checked")
    for path in missing:
        print(f"MISSING  {path} (referenced but not in static/)")
    for path, tag, committed in stale:
        print(f"STALE    {path}  ?v={tag} but last commit {committed}")

    if missing or stale:
        print("\nBump each ?v= tag (e.g. ?v=YYYYMMDD-slug) and consider bumping")
        print("CACHE_VERSION in static/sw.js so old service-worker caches purge.")
        return 1
    print("All versioned refs are fresh.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
