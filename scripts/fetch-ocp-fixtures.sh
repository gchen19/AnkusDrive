#!/usr/bin/env bash
#
# fetch-ocp-fixtures.sh — download the pinned Open Compute Project hardware designs
# AnkusDrive uses as REAL third-party fixtures (issues #497, #498).
#
# These are designs somebody else drew, in tools we do not control, so they test the
# thing our own authored fixtures cannot: does AnkusDrive work on the parts people
# actually make?
#
#   discovery  opencomputeproject/Discovery @ 08f154a  (MIT)
#              mechanical/Discovery_V1_revB/: 26 native .FCStd files, 12 of them
#              built with FreeCAD's SheetMetal addon, plus an A2plus assembly.  ~40 MB
#   evenstar   opencomputeproject/OCP-Telco-Open_3GPP_RU @ 53c42e3  (MIT)
#              the "Evenstar" 8T8R radio unit: a ~200 MB assembly STEP and ~10
#              component STEPs, all Git LFS.                                ~210 MB
#   icepak     the two Ansys Icepak .tzr archives from the same Evenstar pin
#              (2 x ~129 MB). Only needed to inspect what they contain.     ~260 MB
#
# Nothing is vendored: the files land in a cache OUTSIDE the repo and the tests that
# use them skip unless the cache is there (tests/_ocp_fixtures.py).
#
# USAGE
#   scripts/fetch-ocp-fixtures.sh                 # discovery + evenstar
#   scripts/fetch-ocp-fixtures.sh discovery       # just one
#   scripts/fetch-ocp-fixtures.sh evenstar icepak
#
# ENV
#   ANKUSDRIVE_OCP_FIXTURES   cache root (default ${XDG_CACHE_HOME:-~/.cache}/ankusdrive/ocp)
#
# Needs git; evenstar/icepak also need git-lfs. Idempotent: re-running re-checks the
# pin and fetches only what is missing.
set -euo pipefail

ROOT="${ANKUSDRIVE_OCP_FIXTURES:-${XDG_CACHE_HOME:-$HOME/.cache}/ankusdrive/ocp}"

DISCOVERY_URL="https://github.com/opencomputeproject/Discovery.git"
DISCOVERY_SHA="08f154a"
DISCOVERY_PATH="mechanical/Discovery_V1_revB"

EVENSTAR_URL="https://github.com/opencomputeproject/OCP-Telco-Open_3GPP_RU.git"
EVENSTAR_SHA="53c42e3"
EVENSTAR_STEP_INCLUDE="Mechanical/CAD/*.STEP,Mechanical/CAD/*.step,Mechanical/CAD/**/*.stp,Mechanical/CAD/**/*.STP,Mechanical/CAD/**/*.step,Mechanical/CAD/**/*.STEP"
EVENSTAR_ICEPAK_INCLUDE="Mechanical/Icepak Thermal Models/*.tzr"

die() { echo "fetch-ocp-fixtures: $*" >&2; exit 1; }
say() { echo "==> $*"; }

command -v git >/dev/null || die "git is required"

# Clone (blobless, no checkout, LFS smudge off) and pin. $1 dir, $2 url, $3 sha.
clone_pinned() {
  local dir="$1" url="$2" sha="$3"
  if [ ! -d "$dir/.git" ]; then
    mkdir -p "$(dirname "$dir")"
    GIT_LFS_SKIP_SMUDGE=1 git clone --quiet --filter=blob:none --no-checkout "$url" "$dir"
  fi
  git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null \
    || git -C "$dir" fetch --quiet origin
  git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null \
    || die "pinned commit $sha not found in $url"
}

fetch_discovery() {
  local dir="$ROOT/Discovery"
  say "Discovery @ $DISCOVERY_SHA -> $dir"
  clone_pinned "$dir" "$DISCOVERY_URL" "$DISCOVERY_SHA"
  git -C "$dir" sparse-checkout set --no-cone "/$DISCOVERY_PATH/" "/mechanical/Discovery_BOM.xlsx" "/LICENSE*" "/README*"
  GIT_LFS_SKIP_SMUDGE=1 git -C "$dir" checkout --quiet --detach "$DISCOVERY_SHA"
  local n
  n=$(find "$dir/$DISCOVERY_PATH" -name '*.FCStd' | wc -l)
  [ "$n" -ge 1 ] || die "no .FCStd files under $dir/$DISCOVERY_PATH"
  say "Discovery: $n .FCStd files"
}

checkout_evenstar() {
  local dir="$ROOT/Evenstar"
  command -v git-lfs >/dev/null || die "git-lfs is required for evenstar/icepak (apt install git-lfs)"
  clone_pinned "$dir" "$EVENSTAR_URL" "$EVENSTAR_SHA"
  git -C "$dir" sparse-checkout set --no-cone "/Mechanical/CAD/*.STEP" "/Mechanical/CAD/*.step" \
    "/Mechanical/CAD/**/*.stp" "/Mechanical/CAD/**/*.STP" "/Mechanical/CAD/**/*.step" \
    "/Mechanical/CAD/**/*.STEP" "/Mechanical/Icepak Thermal Models/" "/LICENSE*" "/README*"
  GIT_LFS_SKIP_SMUDGE=1 git -C "$dir" checkout --quiet --detach "$EVENSTAR_SHA"
}

fetch_evenstar() {
  local dir="$ROOT/Evenstar"
  say "Evenstar STEP @ $EVENSTAR_SHA -> $dir"
  checkout_evenstar
  git -C "$dir" lfs pull --include "$EVENSTAR_STEP_INCLUDE"
  say "Evenstar: $(find "$dir/Mechanical/CAD" -iname '*.st*p' -size +1k | wc -l) STEP files materialised"
}

fetch_icepak() {
  local dir="$ROOT/Evenstar"
  say "Evenstar Icepak archives @ $EVENSTAR_SHA -> $dir"
  checkout_evenstar
  git -C "$dir" lfs pull --include "$EVENSTAR_ICEPAK_INCLUDE"
}

[ $# -gt 0 ] || set -- discovery evenstar
for what in "$@"; do
  case "$what" in
    discovery) fetch_discovery ;;
    evenstar)  fetch_evenstar ;;
    icepak)    fetch_icepak ;;
    *) die "unknown fixture '$what' (discovery | evenstar | icepak)" ;;
  esac
done
say "done. Cache root: $ROOT"
