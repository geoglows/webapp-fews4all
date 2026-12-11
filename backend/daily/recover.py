#!/usr/bin/env python3
"""Rebuild a day the daily run never produced, from what the archive still holds.

    python backend/daily/recover.py 2026-12-07           plan only
    python backend/daily/recover.py 2026-12-07 --build   assemble and run it

December 2026: ECMWF ran late, GEOGLOWS fell behind, and because the release
took its name from the GEOGLOWS cycle, three mornings of other models were
written into a release dated days earlier. 12-07, 12-09 and 12-10 never existed.

What survived, and why, comes down to how each model names its raw files.

  GloFAS      carries the CYCLE in the filename -- sumAL_medium_AL_2026120900.nc
              -- so three runs into one folder wrote three sets side by side and
              every cycle is still there.

  Flood Hub   carries the RELEASE -- world_flood_status_2026-12-08.json -- so
  and flash   three runs into one folder wrote the same name three times and
              only the last survives.

So a missing day is reassembled rather than refetched: GEOGLOWS comes back from
the bucket, which is addressed by cycle stamp, and GloFAS and Flood Hub come off
disk when their files are still there. Nothing is downloaded that could be
wrong: GloFAS cycles age out of ECPDS and Flood Hub only ever answers with
today, so asking either of them now would return THIS morning's data wearing a
past date -- the exact fault this whole change set exists to stop.

Why assemble a clean folder rather than point step 2 at the old one: find_input
takes the NEWEST file by modification time when a folder holds several, which is
how the published 12-08 release ended up carrying Dec 10's GloFAS. A folder with
one cycle in it has nothing to pick wrongly.

A model whose file did not survive is simply absent, and step 2 reports it in
the release's `missing` list. A day with three honest models beats a day with
four where one is on the wrong date.
"""

import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from common import config as C          # noqa: E402
from common import models as M          # noqa: E402
import step1_fetch as F                 # noqa: E402
import step2_intersect as S2            # noqa: E402

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# models.py has one reader per model rather than a generic one, because the four
# formats have nothing in common. The issue date has to come from the records,
# so the reader is how we get at it.
READERS = {"flood_hub": M.read_flood_hub, "flash": M.read_flash}


def stamp_of(date):
    """`2026-12-07` -> `2026120700`, the GEOGLOWS/GloFAS cycle stamp."""
    return date.replace("-", "") + "00"


def glofas_files(stamp, root=None):
    """Every GloFAS raw carrying this cycle stamp, wherever it was left.

    Searched across the archive rather than in one folder, because the run that
    fetched a cycle filed it under whatever the release was called that morning,
    which during the stall was not this day.
    """
    root = root or C.INPUT_DIR
    out = []
    for release in C.list_releases(root) + _bare_days(root):
        d = C.raw_dir(release, "glofas", root=root)
        if not os.path.isdir(d):
            continue
        out += [os.path.join(d, f) for f in sorted(os.listdir(d)) if stamp in f]
    return out


def _bare_days(root):
    """Day folders with raws but no processed/ — list_releases skips those."""
    out = []
    for y in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        if not re.fullmatch(r"\d{4}", y):
            continue
        for m in sorted(os.listdir(os.path.join(root, y))):
            p = os.path.join(root, y, m)
            if not os.path.isdir(p):
                continue
            for d in sorted(os.listdir(p)):
                rel = f"{y}-{m}-{d}"
                if DATE.fullmatch(rel) and not os.path.isdir(
                        C.processed_dir(rel, root)):
                    out.append(rel)
    return out


def dated_file(model, date, root=None):
    """The surviving Flood Hub / flash file whose CONTENT is this date, or None.

    By content, not by filename: the file that holds 7 Dec's forecasts is called
    world_flood_status_2026-12-06.json, because it was written on the morning the
    release was called 12-06. Reading the issue times out of it is the only
    honest way to know what day it describes.
    """
    root = root or C.INPUT_DIR
    best = None
    for release in C.list_releases(root) + _bare_days(root):
        d = C.raw_dir(release, model, root=root)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            path = os.path.join(d, name)
            try:
                recs = READERS[model](path)
            except Exception as e:
                print(f"  note: could not read {name}: {e}", file=sys.stderr)
                continue
            got, how = S2.model_date(recs or [], path)
            # Only an issue time the model itself published counts. An mtime
            # says when a download finished, and during the stall a file was
            # rewritten days after the forecasts inside it were issued —
            # trusting mtime here would pick exactly the wrong file.
            if got == date and how == "issued_time":
                best = path
    return best


def plan(date, root=None):
    """What this day could be rebuilt from. Reports, decides nothing."""
    stamp = stamp_of(date)
    found = {"geoglows": f"cycle {stamp} (from the bucket)",
             "glofas": glofas_files(stamp, root)}
    for model in ("flood_hub", "flash"):
        found[model] = dated_file(model, date, root)
    return stamp, found


def main(argv=None):
    a = list(argv if argv is not None else sys.argv[1:])
    dates = [x for x in a if DATE.fullmatch(x)]
    if not dates:
        sys.exit(__doc__.strip().splitlines()[0] + "\n\n  "
                 "usage: recover.py YYYY-MM-DD [YYYY-MM-DD ...] [--build]")
    build = "--build" in a
    root = C.INPUT_DIR

    # Step 5 writes current_release.txt for whatever release it just built.
    # That is right every morning and wrong here: rebuilding an old day walks
    # the live pointer BACKWARDS, and a --publish-only afterwards faithfully
    # publishes it, so the map starts showing a day from last week. It is the
    # same hazard --publish-only <date> guards against, except the guard is in
    # the publish and this goes round it. Remember where the pointer was.
    ptr = C.release_pointer()
    try:
        with open(ptr, encoding="utf-8") as fh:
            was = fh.read().strip()
    except OSError:
        was = None

    for date in dates:
        if os.path.isdir(C.processed_dir(date)):
            print(f"{date}: a release already exists — refusing to overwrite it")
            continue
        stamp, found = plan(date, root)
        print(f"\n=== {date}  (cycle {stamp}) ===")
        print(f"  geoglows   {found['geoglows']}")
        gl = found["glofas"]
        print(f"  glofas     {len(gl)} file(s) on disk"
              + (f", from {os.path.dirname(gl[0])}" if gl else " — NOT AVAILABLE"))
        for model in ("flood_hub", "flash"):
            p = found[model]
            print(f"  {model:<10} " + (os.path.basename(p) if p
                                       else "NOT AVAILABLE — overwritten"))
        have = [m for m in ("glofas", "flood_hub", "flash")
                if found[m]] + ["geoglows"]
        print(f"  -> a release with {len(have)} model(s): {', '.join(sorted(have))}")

        if not build:
            continue

        dest_gl = C.raw_dir(date, "glofas", root=root)
        os.makedirs(dest_gl, exist_ok=True)
        for src in gl:
            shutil.copy2(src, os.path.join(dest_gl, os.path.basename(src)))
        for model, ext in (("flood_hub", "json"), ("flash", "geojson")):
            src = found[model]
            if not src:
                continue
            d = C.raw_dir(date, model, root=root)
            os.makedirs(d, exist_ok=True)
            # Renamed to the day it describes. The old name says which morning
            # it was written, which is the thing that was wrong.
            base = os.path.basename(src).rsplit("_", 1)[0]
            shutil.copy2(src, os.path.join(d, f"{base}_{date}.{ext}"))
        print(f"  assembled {C.release_dir(date, root)}")

        F.main(cycle=stamp, release=date, geoglows_only=True, input_root=root)
        import run_daily                 # noqa: E402  (only --build needs it)
        run_daily.main(C.release_dir(date, root))

    if not build:
        print("\nPlan only. Add --build to assemble and run these.")
        return 0

    # Put it back if a recovered day claimed it. Compared as text, which for
    # YYYY-MM-DD is the same as comparing dates.
    try:
        with open(ptr, encoding="utf-8") as fh:
            now = fh.read().strip()
    except OSError:
        now = None
    if was and now and now < was:
        with open(ptr, "w", encoding="utf-8") as fh:
            fh.write(was + "\n")
        print(f"\n  pointer restored to {was} — a recovered day must not\n  become the current release just because it was built last.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
