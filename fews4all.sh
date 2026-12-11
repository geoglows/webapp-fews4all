#!/usr/bin/env bash
#
# The daily FEWS4All run: fetch the models, build the release, publish it.
#
# This script does as little thinking as possible. It gets the environment into
# a known state, then calls the Python that does the actual work and reports
# whether each stage succeeded. Anything that has to READ pipeline state — which
# release is current, whether a model was stale, what to do about a half-finished
# run — lives in Python, where there is a manifest to read instead of text to
# parse. That split is deliberate: a bash script that starts doing `jq` on
# run.json is a bash script that will quietly rot.
#
#     ./fews4all.sh              the normal run
#     ./fews4all.sh --dry-run    ask the bucket what it would fetch, change nothing
#
# Schedule it with `crontab -e`. CRON USES LOCAL TIME, not UTC — worth saying
# because the thing you are waiting for is in UTC: the GEOGLOWS 00Z cycle lands
# about 04:50 UTC. Convert before choosing an hour.
#
#     0 7 * * *  /Users/you/FEWS4All/fews4all.sh >/dev/null 2>&1
#
# 07:00 in US Mountain time is 13:00 UTC, eight hours after the cycle lands, which
# leaves room for a late one. Picking an hour that is only minutes past the usual
# landing time means a slow morning upstream looks like a missing cycle.
#
# Two things cron will not do for you on a laptop: it does not run while the
# machine is asleep, and it does not catch up afterwards. If this needs to happen
# on a machine that sleeps, use launchd instead — a LaunchAgent with
# StartCalendarInterval runs a missed job once the machine wakes.
#
# (cron writes nothing to your terminal, which is why the script keeps its own log.)

# -E  functions and subshells inherit the ERR trap below
# -e  stop at the first command that fails, instead of ploughing on
# -u  using an unset variable is an error, not an empty string
# -o pipefail  a pipeline fails if ANY part of it failed, not just the last
set -Eeuo pipefail

# Where this script lives, however it was invoked — cron runs it from a
# different directory than you do, so nothing can be relative to "here".
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# FEWS_ROOT is set BEFORE the settings are read, so that variables.env can write
# paths like "$FEWS_ROOT/logs" and have them mean something. A settings file is
# sourced, not parsed — every line is a shell command run in order — so anything
# it references must already exist. Set it afterwards and "$FEWS_ROOT/logs"
# quietly becomes "/logs", at the root of the disk.
FEWS_ROOT="$SCRIPT_DIR"
# `set -a` marks everything defined while it is on for EXPORT. Without it the
# settings would be plain shell variables, visible to this script and invisible
# to the python it runs — which is how FLOODS_API_KEY would reach the Flood Hub
# fetcher as an empty string and the model would simply be skipped.
set -a
# shellcheck source=variables.env.example
source "$SCRIPT_DIR/variables.env"
set +a
# ...and defaulted again, in case the settings file blanked it.
FEWS_ROOT="${FEWS_ROOT:-$SCRIPT_DIR}"
LOG_DIR="${LOG_DIR:-$FEWS_ROOT/logs}"
DRY_RUN=""
# Set by the publish step at the end; read by the final summary either way.
PUBLISH_RC=0
GZDIR=""
# --publish-only skips the fetch and the build and runs step 6 against the
# release that is already current. Two uses: testing the upload without waiting
# for a morning, and re-publishing after a run that built fine but exited 3.
PUBLISH_ONLY=0
PUBLISH_DATE=""
# --retry is the afternoon second attempt. GEOGLOWS lands about five hours after
# its nominal 00Z, but when ECMWF runs late it can miss the morning entirely --
# in December 2026 three days in a row went by with the morning run finding the
# same stale cycle. A retry costs one listing request on the days nothing has
# changed, and recovers a whole day on the days something has.
RETRY=""
case "${1:-}" in
  "")             ;;
  --dry-run)      DRY_RUN="--dry-run" ;;
  --retry)        RETRY="--if-newer" ;;
  --publish-only) PUBLISH_ONLY=1; PUBLISH_DATE="${2:-}" ;;
  *) echo "usage: $(basename "$0") [--dry-run | --retry |" \
          "--publish-only [YYYY-MM-DD]]" >&2
     exit 2 ;;
esac

# ---- logging ---------------------------------------------------------------
# Everything from here on goes to the terminal AND to today's log file. `tee -a`
# appends; the >(...) is bash sending our output into that command.
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/$(date -u +%Y-%m-%d).log"
exec > >(tee -a "$LOG") 2>&1
echo "=============================================================="
echo "FEWS4All daily run — $(date -u '+%Y-%m-%d %H:%M:%S')Z"
echo "  root $FEWS_ROOT"
echo "  log  $LOG"

# ---- what to do when something breaks --------------------------------------
fail() {
  echo "FAILED: $1" >&2
  if [ -n "${WEBHOOK_ERROR_URL:-}" ]; then
    curl -fsS -X POST -H 'Content-Type: application/json' \
      -d "{\"text\":\"FEWS4All daily run failed: $1\"}" \
      "$WEBHOOK_ERROR_URL" || true   # a failed alert must not mask the failure
  fi
  exit 1
}
# Any command that fails without being checked lands here, naming the line.
trap 'fail "line $LINENO: $BASH_COMMAND"' ERR

# ---- only one run at a time ------------------------------------------------
# macOS has no `flock`, so the lock is a directory: creating one is atomic, so
# exactly one process can win the race. The PID inside lets us tell a running
# job from a lock left behind by a crash.
LOCK="$FEWS_ROOT/.fews4all.lock"
if [ -d "$LOCK" ]; then
  # Read it once. Interpolating a second `cat` into the message below would run a
  # command that can fail inside a string, which trips the ERR trap and prints a
  # failure for a case that is not one.
  LOCK_PID="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
    echo "Another run is in progress (pid $LOCK_PID). Nothing to do."
    exit 0
  fi
  echo "note: clearing a stale lock from a run that did not finish"
  rm -rf "$LOCK"
fi
mkdir "$LOCK" && echo $$ > "$LOCK/pid"
# ${GZDIR:+"$GZDIR"} expands to the gzip scratch folder if one was made and to
# nothing at all if it was not, so `rm` is never handed an empty argument.
trap 'rm -rf "$LOCK" ${GZDIR:+"$GZDIR"}' EXIT   # runs however we leave

# ---- grace period ----------------------------------------------------------
# A scheduled run you are watching and do not want can be stopped here.
if [ "${SLEEP_LENGTH:-0}" -gt 0 ] && [ -z "$DRY_RUN" ] \
   && [ "$PUBLISH_ONLY" = "0" ]; then
  echo "Starting in ${SLEEP_LENGTH}s — Ctrl-C to cancel."
  sleep "$SLEEP_LENGTH"
fi

# ---- the environment -------------------------------------------------------
# Only the python steps need conda. --publish-only runs none of them, so it
# skips all of this: a recovery path should depend on as little as possible.
if [ "$PUBLISH_ONLY" = "0" ]; then
[ -f "$CONDA_SH" ] || fail "no conda at $CONDA_SH — check CONDA_SH in variables.env"
# conda's own scripts reference unset variables, which `set -u` treats as fatal,
# so it is relaxed just across the activation and turned straight back on.
set +u
# shellcheck disable=SC1090
source "$CONDA_SH"
conda activate "$CONDA_ENV" || fail "could not activate conda env '$CONDA_ENV'"
set -u
echo "  env  $CONDA_ENV ($(python --version 2>&1))"

for cmd in python curl; do
  command -v "$cmd" >/dev/null 2>&1 || fail "'$cmd' is not on the PATH"
done
python -c "import pyarrow" 2>/dev/null || fail "pyarrow is missing from '$CONDA_ENV'"
fi

# ---- the work --------------------------------------------------------------
# Each stage is checked on its own so the message says which one went wrong,
# rather than leaving you to work it out from a stack trace.

if [ "$PUBLISH_ONLY" = "1" ]; then
  echo
  echo "--- steps 1-5 skipped (--publish-only) ------------------------"
else
  echo
  echo "--- step 1: retrieve ------------------------------------------"
  # Exit 4 is step 1 saying "you asked for a newer GEOGLOWS cycle and there is
  # not one". Nothing is wrong, so this leaves quietly rather than calling
  # fail(): the morning's release stands, and rebuilding it from the identical
  # inputs would only churn 1.9 GB and republish the same bytes.
  rc=0
  python "$FEWS_ROOT/backend/daily/step1_fetch.py" $DRY_RUN $RETRY || rc=$?
  if [ "$rc" = "4" ]; then
    echo
    echo "Nothing new since this morning — stopping. $(date -u '+%Y-%m-%d %H:%M:%S')Z"
    exit 0
  fi
  [ "$rc" = "0" ] || fail "step 1 (retrieve)"

  if [ -n "$DRY_RUN" ]; then
    echo
    echo "Dry run — stopping before anything is processed."
    exit 0
  fi

  echo
  echo "--- steps 2-5: build the release ------------------------------"
  python "$FEWS_ROOT/backend/daily/run_daily.py" \
    || fail "steps 2-5 (build)"
fi

# --- step 6: publish to S3 -------------------------------------
# By now the release is on disk and the local pointer already names it, so a
# failure here is not a failed morning — it is a morning whose results did not
# reach the web. Nothing is rolled back; it is reported loudly and the script
# ends with exit code 3, so whatever watches this run can tell "the build
# broke" from "the build worked but the world cannot see it".
#
# Set S3_BUCKET in variables.env to turn the step on. Left blank — which is
# what you want on a laptop — the whole block is skipped.
if [ -n "${S3_BUCKET:-}" ]; then
  echo
  echo "--- step 6: publish to S3 -------------------------------------"
  # S5CMD can be a bare name found on the PATH, or a full path to the binary.
  # A full path is the safer setting on a machine where cron runs this: a
  # scheduled job inherits almost no PATH, so "it works when I type it" and
  # "it works at 06:00" are genuinely different questions.
  S5CMD="${S5CMD:-s5cmd}"
  command -v "$S5CMD" >/dev/null 2>&1 \
    || fail "s5cmd not found as '$S5CMD' — set S5CMD in variables.env to its full path"

  # The same precedence config.py uses, so the shell and the python never
  # disagree about where the data lives.
  DATA_OUT="${FEWS_OUTPUT:-${FEWS_DATA:-$FEWS_ROOT/fews4all_data}}"

  # Which release did the build just make current? The pointer says so.
  # "2026-11-30" has to become "2026/11/30": ${REL//-//} replaces EVERY "-"
  # with "/". A single slash — ${REL/-//} — would replace only the first.
  # With no date, publish whatever the local pointer says is current — the
  # normal morning. With a date, publish that release instead and leave the
  # pointers alone, which is what a backfill of older releases needs: pushing
  # 2026-10-20 must never move the live pointer backwards.
  if [ -n "$PUBLISH_DATE" ]; then
    case "$PUBLISH_DATE" in
      [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
      *) fail "expected a date as YYYY-MM-DD, got '$PUBLISH_DATE'" ;;
    esac
    REL="$PUBLISH_DATE"
  else
    REL="$(cat "$DATA_OUT/current_release.txt")"
  fi
  REL_DIR="$DATA_OUT/${REL//-//}"
  S3_REL="$S3_BUCKET/${REL//-//}"
  [ -d "$REL_DIR/processed" ] || fail "no processed/ folder at $REL_DIR"

  # A bucket with ACLs disabled rejects --acl outright, so this is a setting
  # rather than a hard-coded flag. ACL=() makes an ARRAY, which is how bash
  # passes "either these two words or no word at all" — a plain variable would
  # leave an empty argument behind, and s5cmd would choke on it.
  ACL=()
  [ -n "${S3_ACL:-}" ] && ACL=(--acl "$S3_ACL")
  # Both arrays below are expanded as ${name[@]+"${name[@]}"} rather than the
  # tidier "${name[@]}". macOS still ships bash 3.2, and there an EMPTY array
  # expanded under `set -u` counts as an unbound variable and kills the run.
  # The +-form expands to nothing when the array is empty, and works on both.

  # S3_DRY=1 makes s5cmd print what it would do and upload nothing. It is a
  # GLOBAL flag, so it goes before the subcommand (s5cmd --dry-run sync ...),
  # not after it. Worth running once on a new machine before the first real
  # morning. The gzip mirror is still built, so you also see the sizes.
  DRY=()
  [ "${S3_DRY:-0}" = "1" ] && DRY=(--dry-run)

  # S3 never compresses on the way out: the bytes you upload are the bytes it
  # serves. So upload bytes that are ALREADY gzipped, under the ordinary names
  # (day_00.json, not day_00.json.gz), labelled Content-Encoding: gzip. The
  # browser unpacks them and the app never knows. 46 MB becomes 5 MB, which is
  # the difference between a usable map and a slow one on a phone.
  #
  # mktemp -d makes a scratch folder with a name nothing else can collide with;
  # the EXIT trap set further up removes it however this script ends.
  GZDIR="$(mktemp -d)"
  for f in "$REL_DIR"/processed/*; do
    [ -f "$f" ] || continue
    gzip -9 -c "$f" > "$GZDIR/$(basename "$f")" || fail "could not gzip $f"
  done
  echo "  gzip  $(du -sh "$REL_DIR/processed" | cut -f1) ->" \
       "$(du -sh "$GZDIR" | cut -f1)"

  # 1. the processed folder — the only thing the app actually fetches.
  #    --delete removes whatever is in the bucket under THIS release's
  #    processed/ and no longer in the folder, which is how a rerun that
  #    produces fewer day files stops leaving stale ones behind. It cannot
  #    reach outside the prefix it is handed.
  #
  #    --exit-on-error matters more than it looks: without it s5cmd prints the
  #    objects that failed and still exits 0, so a release missing three day
  #    files would look like a clean upload and the pointers would move on top
  #    of it. With it, one bad object fails the sync and the pointers are held.
  if ! "$S5CMD" ${DRY[@]+"${DRY[@]}"} --profile "$S3_PROFILE" sync --delete --exit-on-error ${ACL[@]+"${ACL[@]}"} \
       --content-encoding gzip "$GZDIR/" "$S3_REL/processed/"; then
    echo "  FAILED  processed/ did not upload" >&2
    PUBLISH_RC=3
  fi

  # 2. the raw downloads — the archive. Nothing fetches these. No --delete,
  #    because an archive should never be thinned out on the strength of one
  #    rerun, and no gzip, because netCDF is already compressed. Set S3_RAWS=0
  #    to keep them local.
  if [ "${S3_RAWS:-1}" = "1" ] && [ -d "$REL_DIR/raw_downloads" ]; then
    if ! "$S5CMD" ${DRY[@]+"${DRY[@]}"} --profile "$S3_PROFILE" sync --exit-on-error ${ACL[@]+"${ACL[@]}"} \
         "$REL_DIR/raw_downloads/" "$S3_REL/raw_downloads/"; then
      echo "  FAILED  raw_downloads/ did not upload" >&2
      PUBLISH_RC=3
    fi
  fi

  # 3. the pointers, LAST, and only if the release itself got there. These two
  #    files are what sends a viewer at a release folder. Publishing them over
  #    a folder that is still uploading points people at half a release — and
  #    a truncated CSV parses fine, it just quietly has fewer rows. Left
  #    uncompressed: one of them is 11 bytes, and gzip would make it bigger.
  #
  #    "no-cache" does not mean "do not cache" — it means "check with the
  #    server before reusing this". Without any Cache-Control header a browser
  #    may invent its own freshness window, and a viewer holding a cached
  #    pointer would keep seeing yesterday's release after today's went up.
  #    The release files underneath need no such header: their names already
  #    change every day.
  if [ -n "$PUBLISH_DATE" ]; then
    echo "  pointers untouched — $REL was published by name, not as current"
  elif [ "$PUBLISH_RC" = "0" ]; then
    for p in current_release.txt releases.json; do
      if ! "$S5CMD" ${DRY[@]+"${DRY[@]}"} --profile "$S3_PROFILE" cp ${ACL[@]+"${ACL[@]}"} \
           --cache-control "no-cache" \
           "$DATA_OUT/$p" "$S3_BUCKET/$p"; then
        echo "  FAILED  $p did not upload" >&2
        PUBLISH_RC=3
      fi
    done
  else
    echo "  held    pointers not moved — the bucket still serves the last" \
         "release that uploaded cleanly" >&2
  fi

  if [ "$PUBLISH_RC" = "0" ]; then
    echo "  done  $S3_REL"
  fi
fi

echo
if [ "$PUBLISH_RC" != "0" ]; then
  echo "Built, but NOT published — $(date -u '+%Y-%m-%d %H:%M:%S')Z"
  exit "$PUBLISH_RC"
fi
echo "Done — $(date -u '+%Y-%m-%d %H:%M:%S')Z"
