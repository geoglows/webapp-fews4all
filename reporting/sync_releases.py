#!/usr/bin/env python3
"""Pull published releases down from the CDN so the reporting scripts can read them.

The pipeline runs on the computation mac; this laptop only reads. Everything the
stats scripts open lives under a release's processed/ folder, and every one of
those is public at

    https://cdn.apps.geoglows.org/fews4all/YYYY/MM/DD/processed/

so this needs no AWS credentials at all -- it is an ordinary HTTPS fetch of a
public file. The files land exactly where a local pipeline run would have put
them, which is why none of the stats scripts had to change: they still just open
a path.

One wrinkle. The objects are stored already-gzipped under their ordinary names
and served with Content-Encoding: gzip, because S3 never compresses on the way
out -- whatever bytes you upload are the bytes it serves. A browser unpacks that
transparently; urllib does not. So this decompresses by hand when the header
says to, rather than writing gzip bytes into a file called .json.

    python reporting/sync_releases.py                 # every published release
    python reporting/sync_releases.py -n 10           # the 10 most recent
    python reporting/sync_releases.py --since 2026-11-01
    python reporting/sync_releases.py --with-summary  # the 8 MB CSVs too

Set FEWS_CDN to point somewhere else; the default is the published origin.
"""

import argparse
import ast
import glob
import gzip
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "backend"))
from common import config as C          # noqa: E402  (after the path fix)

CDN = os.environ.get(
    "FEWS_CDN", "https://cdn.apps.geoglows.org/fews4all").rstrip("/")


class Missing(Exception):
    """The object is not published. See fetch() for why 403 counts as this."""


def fetch(url):
    """The bytes at url, decompressed if the server says they are gzipped."""
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            # S3 never decompresses on the way out, so these arrive as the
            # gzip bytes step 6 uploaded. A browser unpacks that silently;
            # urllib does not, and would hand us gzip bytes in a .json file.
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw
    except urllib.error.HTTPError as e:
        # 403 and 404 both mean "not published" here. A public bucket policy
        # that grants only s3:GetObject cannot answer 404 for a key that does
        # not exist -- saying so would tell an anonymous caller which keys are
        # there -- so it refuses instead. Treating 403 as a hard error is why
        # the first run died partway: a release that ends early genuinely has
        # fewer day files, and asking for one is normal, not a failure.
        if e.code in (403, 404):
            raise Missing(url) from None
        raise


def earliest_needed():
    """The oldest release any stats script reads by default.

    Each of them carries its own FORECASTER_SINCE -- the release before which
    its numbers would be measuring a different system. Rather than keep a
    fourth copy of that date here, where it would quietly drift out of step,
    this reads the constant straight out of the scripts. ast.parse rather than
    import, because importing them would drag in numpy, h3 and openpyxl to
    learn one string.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    found = []
    for path in sorted(glob.glob(os.path.join(here, "stats", "*.py"))):
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), path)
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "FORECASTER_SINCE" in names and isinstance(node.value, ast.Constant):
                found.append(node.value.value)
    return min(found) if found else None


def published():
    """The release names the bucket currently advertises, oldest first."""
    idx = json.loads(fetch(f"{CDN}/{C.RELEASE_INDEX}"))
    return sorted(r["release"] for r in idx["releases"])


def wanted(release, last_day, with_summary):
    """The files under processed/ that something in reporting/ actually opens.

    Not the whole release. flash_areas.geojson is the app's, and no stats
    script touches it; the summary CSV is for humans and is 8 MB. Pulling
    either would be bytes over the wire that nothing ever reads.
    """
    names = [C.PROCESSED[k] for k in ("release", "forecasts", "cell_index")]
    names += [C.PROCESSED["day"].format(day=d) for d in range(last_day + 1)]
    if with_summary:
        names.append(C.PROCESSED["summary"].format(release=release))
    return names


def sync(release, with_summary=False, force=False):
    """Make this laptop's processed/ for one release match the bucket's.

    Returns (fetched, skipped, missing). `missing` is not an error: a release
    that ends early genuinely has fewer day files, and coverage_trend already
    steps over the ones that are not there.
    """
    base = C.processed_dir(release)
    os.makedirs(base, exist_ok=True)
    remote = f"{CDN}/{release.replace('-', '/')}/processed"

    # release.json first, because last_day is what says how many day files
    # this release even has. Asking for a fixed 16 would invent 404s on any
    # morning a model delivered a shorter horizon.
    meta = os.path.join(base, C.PROCESSED["release"])
    if force or not os.path.exists(meta):
        blob = fetch(f"{remote}/{C.PROCESSED['release']}")   # Missing -> caller
        with open(meta, "wb") as fh:
            fh.write(blob)
    with open(meta, encoding="utf-8") as fh:
        last_day = json.load(fh).get("last_day", 0)

    got = skip = gone = 0
    for name in wanted(release, last_day, with_summary):
        path = os.path.join(base, name)
        if os.path.exists(path) and not force:
            skip += 1
            continue
        try:
            blob = fetch(f"{remote}/{name}")
        except Missing:
            gone += 1
            continue
        with open(path, "wb") as fh:
            fh.write(blob)
        got += 1
    return got, skip, gone


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-n", "--releases", type=int,
                    help="only the N most recent published releases")
    ap.add_argument("--since", metavar="YYYY-MM-DD",
                    help="only releases on or after this date (default: the "
                         "oldest any stats script reads)")
    ap.add_argument("--all", action="store_true",
                    help="every published release, ignoring that default")
    ap.add_argument("--with-summary", action="store_true",
                    help="also pull summary_*.csv (about 8 MB each, and "
                         "nothing in reporting/ reads them)")
    ap.add_argument("--force", action="store_true",
                    help="re-fetch files that are already here")
    cli = ap.parse_args(argv)

    names = published()
    since = cli.since or (None if cli.all else earliest_needed())
    if since:
        names = [r for r in names if r >= since]
    if cli.releases:
        names = names[-cli.releases:]
    window = f" from {since}" if since else ""
    print(f"{len(names)} release(s){window} — {CDN}")

    total = 0
    for r in names:
        got, skip, gone = sync(r, cli.with_summary, cli.force)
        total += got
        if got or gone:
            note = f", {gone} not published" if gone else ""
            print(f"  {r}  {got} fetched, {skip} already here{note}")
    print(f"done — {total} file(s) fetched")

    # The pointers last, so a run interrupted halfway does not leave this
    # laptop claiming a release it only partly has.
    root = C.DATA_DIR
    for p in (C.RELEASE_INDEX, "current_release.txt"):
        blob = fetch(f"{CDN}/{p}")
        with open(os.path.join(root, p), "wb") as fh:
            fh.write(blob)


if __name__ == "__main__":
    main()
