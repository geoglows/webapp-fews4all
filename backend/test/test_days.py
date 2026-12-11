#!/usr/bin/env python3
"""Four models, four ideas of "day 0", one calendar.

    python3 backend/test/test_days.py

The bug these pin shipped in release 2026-12-08, and like the ones in
test_publish.py it raised nothing: every model reported ok, no counter looked
odd, and the map drew.

GEOGLOWS stalled on its 12-08 cycle for three mornings while ECMWF ran late.
The release took its name from that cycle, so the runs on the 9th and the 10th
wrote GloFAS and Flood Hub data from those days into a release dated the 8th --
and the two then sheared apart in opposite directions. GloFAS stamps a lead
BAND counted from its own cycle, so its 12-10 band 0 was read as day 0 of a
12-08 release, two days early. Flood Hub publishes real start and end times, so
its 12-11 window landed on day 3, two days late. Same release, same hexagon,
two days of disagreement that was pure bookkeeping -- and agreement counts are
built by asking which models name the same day.

The fix is that assign_days takes each model's own cycle date and shifts the
lead-index models onto the release's calendar. Flood Hub is exempt because its
dates are already absolute; shifting it too would count the gap twice.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from common import config as C          # noqa: E402
from common import models as M          # noqa: E402

PASS, FAIL = [], []
LAST = C.HORIZON_DAYS - 1


def ok(cond, what):
    (PASS if cond else FAIL).append(what)
    print(("  pass  " if cond else "  FAIL  ") + what)


def rec(model, **kw):
    r = {"model": model, "day_from": "", "day_to": "",
         "lead_time_days": "", "start_time": "", "end_time": ""}
    r.update(kw)
    return r


def span(r, release, **issued):
    M.assign_days([r], release, issued=issued or None)
    return r["day_from"], r["day_to"]


def test_aligned():
    print("\nWhen every cycle IS the release date, nothing moves")
    ok(span(rec("geoglows", lead_time_days="3"), "2026-12-11",
            geoglows="2026-12-11") == (3, 3),
       "a GEOGLOWS step 3 is day 3")
    ok(span(rec("glofas", day_from=1, day_to=3), "2026-12-11",
            glofas="2026-12-11") == (1, 3),
       "a GloFAS band 1-3 is days 1-3")
    ok(span(rec("flash"), "2026-12-11", flash="2026-12-11") == (0, 1),
       "a flash warning is today and tomorrow")
    ok(span(rec("flood_hub", start_time="2026-12-13T00:00:00Z",
                end_time="2026-12-14T00:00:00Z"), "2026-12-11",
            flood_hub="2026-12-11") == (2, 3),
       "Flood Hub reads its own dates, as it always did")


def test_behind():
    print("\nA model BEHIND the release — the late-GEOGLOWS case")
    ok(span(rec("geoglows", lead_time_days="3"), "2026-12-11",
            geoglows="2026-12-10") == (2, 2),
       "step 3 of a 12-10 cycle is 12-13, which is day 2 of a 12-11 release")
    ok(span(rec("geoglows", lead_time_days="0"), "2026-12-11",
            geoglows="2026-12-10") == (None, None),
       "a step that lands before day 0 is dropped, not pinned onto today")
    ok(span(rec("flood_hub", start_time="2026-12-09T00:00:00Z",
                end_time="2026-12-10T00:00:00Z"), "2026-12-11",
            flood_hub="2026-12-11") == (None, None),
       "and so is a Flood Hub window that already closed")
    ok(span(rec("geoglows", lead_time_days="1"), "2026-12-11",
            geoglows="2026-12-10") == (0, 0),
       "the step that straddles day 0 is kept")


def test_ahead():
    print("\nA model AHEAD of the release — what actually shipped in 12-08")
    ok(span(rec("glofas", day_from=0, day_to=0), "2026-12-08",
            glofas="2026-12-10") == (2, 2),
       "GloFAS band 0 of a 12-10 cycle is day 2 of a 12-08 release")
    ok(span(rec("glofas", day_from=0, day_to=0), "2026-12-08") == (0, 0),
       "and without a cycle date it reads as day 0 — the shipped behaviour")
    ok(span(rec("flash"), "2026-12-08", flash="2026-12-10") == (2, 3),
       "flash moves with everyone else rather than pinning to today")

    g = rec("glofas", day_from=0, day_to=0)
    f = rec("flood_hub", start_time="2026-12-10T00:00:00Z",
            end_time="2026-12-10T12:00:00Z")
    M.assign_days([g, f], "2026-12-08",
                  issued={"glofas": "2026-12-10", "flood_hub": "2026-12-10"})
    ok(g["day_from"] == f["day_from"] == 2,
       "two models describing 2026-12-10 now name the same day (they did not)")


def test_edges():
    print("\nEdges")
    ok(span(rec("geoglows", lead_time_days="15"), "2026-12-08",
            geoglows="2026-12-10") == (LAST, LAST),
       "a shift past the horizon clamps — the far edge is a display limit")
    ok(span(rec("glofas", day_from=0, day_to=3), "2026-12-11",
            glofas="2026-12-09") == (0, 1),
       "a band straddling day 0 keeps only the part this release covers")
    ok(span(rec("glofas"), "2026-12-08", glofas="2026-12-10") == (0, LAST),
       "a row with no band still spans the horizon — absence, not a guess")
    ok(span(rec("geoglows", lead_time_days="2"), "2026-12-08",
            glofas="2026-12-10") == (2, 2),
       "a model with no cycle date of its own is left exactly where it was")

    rows = [rec("geoglows", lead_time_days="1"), rec("glofas")]
    t = M.assign_days(rows, "2026-12-08", issued={"geoglows": "2026-12-08"})
    ok(t["geoglows"]["dated"] == 1 and t["glofas"]["spanned"] == 1,
       "the dated/spanned tally still reports what step 2 prints")

    rows = [rec("geoglows", lead_time_days="0"), rec("geoglows", lead_time_days="4")]
    t = M.assign_days(rows, "2026-12-11", issued={"geoglows": "2026-12-10"})
    ok(t["geoglows"]["before"] == 1 and t["geoglows"]["dated"] == 1,
       "and counts what it dropped, so the log can say so")


def main():
    test_aligned()
    test_behind()
    test_ahead()
    test_edges()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
