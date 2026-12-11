#!/usr/bin/env python3
"""Cycles the bucket published that no release was ever built from.

    python3 backend/test/test_gaps.py

December 2026: ECMWF ran late, GEOGLOWS fell behind, then caught up in a burst.
Cycles 2026120900, 2026121000 and 2026121100 all landed between one morning's
run and the next. latest_cycle() returns the newest stamp, so the run took
2026121100 -- correctly -- and the other two were passed over for good, because
nothing in the daily path ever looks backwards. Three days lost to an outage
that had already finished.
"""

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)
sys.path.insert(0, os.path.join(BACKEND, "daily"))

from common import config as C          # noqa: E402
import step1_fetch as F                 # noqa: E402
import cycle_gaps as G                  # noqa: E402

PASS, FAIL = [], []


def ok(cond, what):
    (PASS if cond else FAIL).append(what)
    print(("  pass  " if cond else "  FAIL  ") + what)


def make_release(root, date, cycle):
    """A release on disk, as thin as cycle_of needs it to be."""
    d = C.processed_dir(date, root)
    os.makedirs(d, exist_ok=True)
    run = {"run": {"models": {"geoglows": {
        "file": f"mapstyletable_605_{cycle}.parquet"}}}} if cycle else {"run": {}}
    with open(os.path.join(d, C.PROCESSED["release"]), "w", encoding="utf-8") as fh:
        json.dump(run, fh)


def test_cycle_of(root):
    print("\nReading a release's cycle back")
    make_release(root, "2026-12-08", "2026120800")
    ok(G.cycle_of("2026-12-08", root) == "2026120800",
       "the cycle comes out of release.json, which pruning never touches")
    make_release(root, "2026-12-05", None)
    ok(G.cycle_of("2026-12-05", root) is None,
       "a release with no geoglows record claims no cycle")
    ok(G.cycle_of("2026-01-01", root) is None,
       "and a release that is not there is not an error")


def test_gaps(root):
    print("\nFinding the gaps")
    for date, cyc in (("2026-12-06", "2026120600"), ("2026-12-11", "2026121100")):
        make_release(root, date, cyc)
    held = ["2026120600", "2026120700", "2026120800", "2026120900",
            "2026121000", "2026121100"]
    keep, F.s3_list = F.s3_list, lambda *a, **k: ([], [f"x/{s}/" for s in held])
    try:
        unused, offered, used = G.gaps(root, since="2026-12-06")
    finally:
        F.s3_list = keep

    ok(set(used) == {"2026120600", "2026120800", "2026121100"},
       f"every release's cycle counts as used ({len(used)})")
    ok(unused == ["2026120700", "2026120900", "2026121000"],
       f"and the rest are the gaps ({unused})")
    ok("2026120800" not in unused,
       "a cycle used by a release is not a gap, whatever date it was used on")
    ok(len(offered) == 6, "the floor keeps pre-archive cycles out of the count")


def test_floor(root):
    print("\nThe floor")
    held = ["2025010100", "2026120600", "2026120700"]
    keep, F.s3_list = F.s3_list, lambda *a, **k: ([], [f"x/{s}/" for s in held])
    try:
        unused, offered, _u = G.gaps(root)
    finally:
        F.s3_list = keep
    ok("2025010100" not in unused,
       "a cycle older than anything published is pre-history, not a gap")
    ok("2026120700" in unused, "and the real gap still shows")


def main():
    root = tempfile.mkdtemp(prefix="fews-gaps-")
    try:
        test_cycle_of(root)
        test_gaps(root)
        test_floor(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
