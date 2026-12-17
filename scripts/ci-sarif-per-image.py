#!/usr/bin/env python3
"""Make one image's trivy SARIF attributable, and small enough to be kept whole.

GitHub code scanning keeps only the 5,000 most severe results of an upload and drops
the rest, and it treats results with the same rule and location as one alert. The heavy
image has over 5,000 rows, about half of them `linux-libc-dev` (kernel CVEs), and trivy
gives `Python` or `opt/...` as the location whichever image it scanned. So:

  * every location is put under IMAGE (e.g. `ankusdrive-heavy-amd64`);
  * the `linux-libc-dev` rows go to their own file, uploaded as its own category.

Nothing is dropped: the two files together hold every result of the input.

usage: ci-sarif-per-image.py IN.sarif IMAGE OUT.sarif OUT-kernel.sarif
"""
import copy
import json
import sys

KEPT_BY_GITHUB = 5000
LANGUAGE_TARGETS = ("Python", "Node.js")
LANGUAGE_FILES = ("/METADATA", "/PKG-INFO", ".egg-info", "/package.json")


def split(sarif: dict, image: str) -> tuple[dict, dict]:
    """(every other package, linux-libc-dev), each a complete SARIF document."""
    other, kernel = copy.deepcopy(sarif), copy.deepcopy(sarif)
    for doc, want_kernel in ((other, False), (kernel, True)):
        for run in doc["runs"]:
            kept = [r for r in run.get("results") or []
                    if r["message"]["text"].startswith("Package: linux-libc-dev\n") == want_kernel]
            for result in kept:
                for loc in result.get("locations", []):
                    art = loc["physicalLocation"]["artifactLocation"]
                    # A language package is at its metadata file, or at its ecosystem's
                    # name. Anything else is an OS package, which trivy puts at the
                    # image's name, or a PR archive's path: use one name for both.
                    in_image = art["uri"] in LANGUAGE_TARGETS or art["uri"].endswith(LANGUAGE_FILES)
                    art["uri"] = f"{image}/{art['uri']}" if in_image else image
            run["results"] = kept
    return other, kernel


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    src, image, *outs = argv[1:]
    with open(src, encoding="utf-8") as f:
        docs = split(json.load(f), image)
    for doc, out in zip(docs, outs):
        with open(out, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        n = sum(len(run["results"]) for run in doc["runs"])
        print(f"{out}: {n} results")
        if n > KEPT_BY_GITHUB:
            print(f"::warning::{out} has {n} results; GitHub keeps the {KEPT_BY_GITHUB} most severe")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
