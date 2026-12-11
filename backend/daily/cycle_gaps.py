#!/usr/bin/env python3
"""Published GEOGLOWS cycles this archive never used.

    python backend/daily/cycle_gaps.py              report
    python backend/daily/cycle_gaps.py --fill       and rebuild them
    python backend/daily/cycle_gaps.py --since 2026-12-01

step1_fetch.latest_cycle() returns the newest stamp the bucket holds. That is
the right answer every morning and the wrong one after an outage.

In December 2026 ECMWF ran late, GEOGLOWS fell behind, and then caught up in a
burst: cycles 2026120900, 2026121000 and 2026121100 all landed between one
morning's run and the next. The run took 2026121100, correctly, and the other
two were passed over -- published, sitting in the bucket, and unreachable by the
daily path ever after, because nothing looked backwards. Three days were lost to
an outage that had already ended.

This looks backwards. It reads the cycle out of every release the archive holds,
asks the bucket what it offers, and reports the difference.

WHAT A GAP CAN AND CANNOT RECOVER. The GEOGLOWS bucket is addressed by cycle
stamp, so an old cycle comes back exactly as it was. The other three cannot:
GloFAS cycles age out of ECPDS, and Flood Hub only ever answers with today. So a
recovered day is a GEOGLOWS-ONLY release, with the other three models listed in
`missing`. That is the trade -- one model, honestly labelled, against the day
not existing at all. --fill never touches a date that already has a release.
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import json                             # noqa: E402
from common import config as C          # noqa: E402
import step1_fetch as F                 # noqa: E402

# mapstyletable_605_2026120800.parquet -> 2026120800
STAMP = re.compile(r"_(\d{10})\.parquet$")


def cycle_of(release, root=None):
    """The GEOGLOWS cycle a published release was built from, or None.

    Read from release.json rather than the fetch record, because processed/ is
    never pruned and raw_downloads/ is -- RAW_KEEP drops the GEOGLOWS parquets
    after every run, and on a machine that only reads releases the raws were
    never there at all.
    """
    p = os.path.join(C.processed_dir(release, root), C.PROCESSED["release"])
    try:
        with open(p, encoding="utf-8") as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return None
    name = ((got.get("run") or {}).get("models") or {}).get("geoglows", {}).get("file")
    m = STAMP.search(name or "")
    return m.group(1) if m else None


def consumed(root=None):
    """{cycle: release} for every release in the archive that used one."""
    out = {}
    for release in C.list_releases(root):
        c = cycle_of(release, root)
        if c:
            out[c] = release
    return out


def gaps(root=None, since=None):
    """(unused, held) — cycles the bucket offers that no release was built from.

    Bounded below by the archive's own first release: cycles older than anything
    we have ever published are not gaps, they are the years before we started.
    """
    _objs, folders = F.s3_list(C.GEOGLOWS_PREFIX, delimiter="/")
    held = sorted(f.rstrip("/").rsplit("/", 1)[-1] for f in folders)
    held = [s for s in held if re.fullmatch(r"\d{10}", s)]

    used = consumed(root)
    floor = since or (min(used.values()) if used else None)
    if floor:
        edge = floor.replace("-", "")
        held = [s for s in held if s[:8] >= edge]
    return [s for s in held if s not in used], held, used


def main(argv=None):
    a = list(argv if argv is not None else sys.argv[1:])
    since = a[a.index("--since") + 1] if "--since" in a else None
    fill = "--fill" in a
    root = C.OUTPUT_DIR

    unused, held, used = gaps(root, since)
    print(f"{len(held)} cycle(s) offered from {since or 'the first release'} on, "
          f"{len(used)} used by a release")
    if not unused:
        print("No gaps — every cycle the bucket offers is in a release.")
        return 0

    print(f"\n{len(unused)} cycle(s) published but never used:")
    todo = []
    for stamp in unused:
        date = F.release_of(stamp)
        have = os.path.isdir(C.processed_dir(date, root))
        note = f"a release for {date} already exists, built from another cycle" \
            if have else "no release for that date"
        print(f"  {stamp}  ->  {date}   {note}")
        if not have:
            todo.append((stamp, date))

    if not todo:
        print("\nNothing to fill: every one of those dates already has a release.")
        return 0

    if not fill:
        print(f"\n{len(todo)} day(s) could be recovered as GEOGLOWS-only releases."
              f"\nRe-run with --fill, or do one by hand:")
        stamp, date = todo[0]
        print(f"  python {os.path.relpath(__file__)} --fill")
        print(f"  # or, for just that day:")
        print(f"  python backend/daily/step1_fetch.py --geoglows-only "
              f"--release {date} --cycle {stamp}")
        print(f"  python backend/daily/run_daily.py --input "
              f"{C.release_dir(date, C.INPUT_DIR)}")
        return 0

    import run_daily                     # noqa: E402  (only --fill needs it)
    for stamp, date in todo:
        print(f"\n=== recovering {date} from cycle {stamp} "
              f"(GEOGLOWS only) ===")
        F.main(cycle=stamp, release=date, geoglows_only=True)
        run_daily.main(C.release_dir(date, C.INPUT_DIR))
    print(f"\nRecovered {len(todo)} day(s). Each carries GEOGLOWS alone; the "
          f"other three models were not available to re-fetch.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
