#!/usr/bin/env bash
# Rebuild every generated table and figure under reporting/out/.
#
# Nothing regenerates on its own. A table's .csv and .tex, and a figure's .pdf,
# are OUTPUTS: editing the script or the .mmd that produced one changes nothing
# on the page until that producer is run again. This script is the "run them
# again" step, so the manual is never built from a stale artefact.
#
# None of what it writes is in git, so a fresh clone has to run this once
# before the manual will compile. See reporting/.gitignore for why.
#
#   ./regenerate.sh              everything
#   ./regenerate.sh tables       the three table scripts
#   ./regenerate.sh figures      coverage trend + forecast timeline
#   ./regenerate.sh timeline     the forecast timeline alone (fastest loop)
#   ./regenerate.sh workbook     just the spreadsheet
#
# Anything after the target is passed straight to the python producers, so the
# flags they share work here too:
#
#   ./regenerate.sh tables --since 2026-11-08
#   ./regenerate.sh all -n 5
#
# The timeline ignores those flags -- it reads no data, only the .mmd.
#
# WHERE THE DATA COMES FROM. This laptop keeps no fews4all_data. The pipeline
# runs on the computation mac and publishes to the bucket; everything here
# reads what was published, pulled down into out/data/ by sync_releases.py
# before any generator runs. So a table can only ever be built from data that
# is actually live -- the failure where a figure is quietly computed from a
# release that was never published cannot happen.
#
# The cache is ordinary disposable output: it sits under out/, which is
# gitignored, and deleting it costs a re-download, nothing more. Pass
# --no-sync to work offline from whatever is already cached, --cdn to ignore a
# local fews4all_data and read the published copy instead, and --refresh to
# re-fetch a window rather than only its missing files -- needed after a
# release has been rebuilt, since the cache cannot tell a corrected file from
# the one it already has.
#
# A machine that HAS fews4all_data -- the computation mac -- uses it and never
# touches the network. A machine that does not -- this laptop -- syncs. Neither
# needs to be told which it is.
#
# Afterwards, build the manual itself:  cd reporting/manual && latexmk -pdf main.tex
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$HERE/out"

target="all"
if [ $# -gt 0 ] && [[ "$1" != -* ]]; then target="$1"; shift; fi

# --no-sync is ours; everything else belongs to the python producers. Strip it
# out before they see it, or argparse refuses the whole invocation.
do_sync=1
use_cdn=0
refresh=""
keep=()
for a in "$@"; do
  case "$a" in
    --no-sync) do_sync=0 ;;
    --cdn)     use_cdn=1 ;;
    # The sync only fetches what is MISSING, which is right almost always and
    # wrong after a release is rebuilt: the files are already in the cache, so
    # the corrected ones never arrive and a table is quietly built from the
    # version that was withdrawn. --refresh re-fetches the whole window.
    --refresh) refresh="--force" ;;
    *)         keep+=("$a") ;;
  esac
done
set -- ${keep[@]+"${keep[@]}"}

# Only the window flags are forwarded to the sync. Handing it "$@" wholesale
# would pass --day or --tex too and argparse would reject the lot, so the three
# flags it genuinely shares with the generators are picked out by name. Both
# spellings, because `--since X` and `--since=X` are the same thing to argparse
# and not to a shell loop.
window=()
i=1
while [ $i -le $# ]; do
  a="${!i}"
  case "$a" in
    -n|--releases|--since) j=$((i+1)); window+=("$a" "${!j}"); i=$((i+2)) ;;
    --releases=*|--since=*) window+=("$a"); i=$((i+1)) ;;
    *) i=$((i+1)) ;;
  esac
done

# ---- where the data comes from --------------------------------------------
# Decided once, and announced, because a table built from a different source
# than you believe is the kind of wrong that looks right.
#
#   FEWS_DATA already exported  -> you have said where; nothing is second-
#                                  guessed and nothing is synced
#   fews4all_data/ has releases -> this machine builds them, so read them.
#                                  That is the computation mac, and it needs no
#                                  network to make a figure
#   neither                     -> the published copy, pulled into out/data/.
#                                  That is this laptop
#
# --cdn forces the last branch on a machine that has local releases, which is
# how you check that a table comes out the same from published data as from the
# data it was published from.
LOCAL="$ROOT/fews4all_data"
if [ -n "${FEWS_DATA:-}" ]; then
  DATA="$FEWS_DATA"
  origin="FEWS_DATA from your environment"
  do_sync=0
elif [ "$use_cdn" = "0" ] \
     && ls -d "$LOCAL"/[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9] \
        >/dev/null 2>&1; then
  DATA="$LOCAL"
  export FEWS_DATA="$DATA"
  origin="local fews4all_data ($(ls -d "$LOCAL"/[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9] | wc -l | tr -d " ") releases)"
  do_sync=0
else
  DATA="$OUT/data"
  export FEWS_DATA="$DATA"
  origin="the published bucket, synced into out/data"
fi
echo "  data $origin"

# Which python runs the generators. They need pyarrow, numpy, h3 and openpyxl;
# the timeline needs none of it.
PY=python3
command -v python >/dev/null 2>&1 && PY=python

# If the shell is ALREADY in an env that can do the work -- the usual case, you
# ran `conda activate hydroinformatics` an hour ago -- use it and leave it
# alone. Activating from inside an active env is how you end up running in a
# different one than the prompt claims. Only fall back to variables.env when
# the current python cannot import what the scripts need.
activate() {
  [ -n "${FEWS_ENV_READY:-}" ] && return 0
  FEWS_ENV_READY=1

  if "$PY" -c "import pyarrow, numpy, openpyxl" >/dev/null 2>&1; then
    echo "  env  the active python ($("$PY" --version 2>&1))"
    return 0
  fi

  # FEWS_ROOT is exported BEFORE the settings are read, exactly as fews4all.sh
  # does it: variables.env writes paths like "$FEWS_ROOT/logs", and a settings
  # file is a shell script, so anything it references must already exist. Under
  # `set -u` an unset one is not a blank, it is a fatal error.
  export FEWS_ROOT="$ROOT"
  # shellcheck source=../variables.env.example
  set +u; source "$ROOT/variables.env"; set -u

  [ -f "${CONDA_SH:-}" ] || {
    echo "This python cannot import pyarrow, and there is no conda at" >&2
    echo "  '${CONDA_SH:-<CONDA_SH unset>}' to fall back to." >&2
    echo "Either activate the project env first (conda activate \$CONDA_ENV)" >&2
    echo "or fix CONDA_SH in variables.env." >&2
    exit 1
  }
  set +u; source "$CONDA_SH"; conda activate "$CONDA_ENV"; set -u
  PY=python
  echo "  env  $CONDA_ENV ($(python --version 2>&1))"
}

# Pull down whatever the bucket has published, into out/data/. Runs once per
# invocation however many generators follow, the same way activate() does --
# three producers in a row should not mean three passes over the network.
#
# It fetches only what is missing, so the usual run is a handful of files for
# this morning's release and the rest is already here. It needs no AWS
# credentials: the data is public through the CDN.
sync() {
  [ "$do_sync" = "1" ] || return 0
  [ -n "${FEWS_SYNCED:-}" ] && return 0
  FEWS_SYNCED=1
  activate
  echo "== sync from the bucket"
  mkdir -p "$DATA"
  "$PY" "$HERE/sync_releases.py" ${window[@]+"${window[@]}"} $refresh
}

# Each script prints its table and writes its own .csv and .tex into out/.
# No output paths here: a path in two places is a path that goes wrong in one.
tables() {
  activate
  sync
  echo "== tables"
  "$PY" "$HERE/stats/model_coverage.py"     "$@"
  "$PY" "$HERE/stats/return_period_flow.py" "$@"
  "$PY" "$HERE/stats/blob_extent.py"        "$@"
}

trend() {
  activate
  sync
  echo "== coverage trend"
  "$PY" "$HERE/stats/coverage_trend.py" "$@"
}

# One workbook, every table a sheet. It re-measures rather than reading the
# .csv files back, so a sheet can never disagree with the table it came from.
workbook() {
  activate
  sync
  echo "== workbook"
  "$PY" "$HERE/stats/workbook.py" "$@"
}

# mermaid-cli is a node tool, not a python one -- if mmdc is not on PATH, npx
# fetches it on the spot, which needs a network connection the first time.
timeline() {
  echo "== forecast timeline"
  local mmd="$HERE/diagrams/forecast-timeline.mmd"
  local out="$OUT/figures/forecast-timeline.pdf"
  mkdir -p "$(dirname "$out")"
  if command -v mmdc >/dev/null 2>&1; then
    mmdc -i "$mmd" -o "$out" -b white --pdfFit
  else
    npx -y @mermaid-js/mermaid-cli -i "$mmd" -o "$out" -b white --pdfFit
  fi
  echo "wrote $out"
}

case "$target" in
  all)      tables "$@"; trend "$@"; timeline; workbook "$@" ;;
  tables)   tables "$@" ;;
  figures)  trend "$@"; timeline ;;
  trend)    trend "$@" ;;
  timeline) timeline ;;
  workbook) workbook "$@" ;;
  *) echo "unknown target '$target' -- use all, tables, figures, trend, timeline or workbook" >&2; exit 2 ;;
esac

echo
echo "done -- everything is under reporting/out/"
echo "  tables   $OUT/tables      (.csv for the numbers, .tex for the manual)"
echo "  figures  $OUT/figures     (.pdf, found by \\graphicspath in main.tex)"
echo "  book     $OUT/fews4all-tables.xlsx"
echo "  manual   $OUT/manual      (latexmk writes the PDF here)"
echo "  data     $DATA   (synced from the bucket; safe to delete)"
