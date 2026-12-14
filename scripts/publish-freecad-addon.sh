#!/usr/bin/env bash
# Publish the FreeCAD companion workbench (freecad-addon/) to the `freecad-addon`
# branch, which is what FreeCAD's Addon Manager installs (issue #571).
#
# The Addon Manager downloads a whole branch and needs package.xml at its root.
# Installing from main would pull ~60 MB of AnkusDrive, so the index points at this
# small branch. (main also has a package.xml, for when the Addon Manager re-clones
# main with git; see docs/freecad-addon/README.md.)
# This script makes one commit whose tree is exactly freecad-addon/
# at the given commit, on top of the branch's current tip, so the branch only ever
# moves forward and users' installs update cleanly. Nothing else in the repo changes.
#
# Usage:  scripts/publish-freecad-addon.sh [COMMIT] [--dry-run]
#   COMMIT   what to publish (default HEAD; normally main after a merge)
#   BRANCH   env, target branch (default freecad-addon)
#   REMOTE   env, remote (default origin)
set -euo pipefail

COMMIT=HEAD
DRY=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -h|--help) sed -n 2,16p "$0"; exit 0 ;;
    *) COMMIT="$a" ;;
  esac
done
BRANCH="${BRANCH:-freecad-addon}"
REMOTE="${REMOTE:-origin}"

sha=$(git rev-parse --verify "$COMMIT^{commit}")
tree=$(git rev-parse --verify "$sha:freecad-addon") || {
  echo "no freecad-addon/ folder at $sha" >&2; exit 1; }
git cat-file -e "$tree:package.xml" || { echo "freecad-addon/package.xml missing at $sha" >&2; exit 1; }

parent=""
if git fetch --quiet "$REMOTE" "refs/heads/$BRANCH:refs/remotes/$REMOTE/$BRANCH" 2>/dev/null; then
  parent=$(git rev-parse "refs/remotes/$REMOTE/$BRANCH")
  if [ "$(git rev-parse "$parent^{tree}")" = "$tree" ]; then
    echo "$BRANCH already has freecad-addon/ from $(git rev-parse --short "$sha"); nothing to publish"
    exit 0
  fi
fi

msg="Publish freecad-addon/ from $(git rev-parse --short "$sha")

Tree of freecad-addon/ at $sha, for FreeCAD's Addon Manager.
Made by scripts/publish-freecad-addon.sh; edit freecad-addon/ on main, not this branch."
commit=$(git commit-tree "$tree" ${parent:+-p "$parent"} -m "$msg")
echo "new $BRANCH commit $(git rev-parse --short "$commit") (tree of freecad-addon/ at $(git rev-parse --short "$sha"))"
if [ "$DRY" = 1 ]; then
  echo "dry run: not pushed"
  exit 0
fi
git push "$REMOTE" "$commit:refs/heads/$BRANCH"
