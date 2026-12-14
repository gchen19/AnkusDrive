"""``python -m ankusdrive_analysis.sidecar FILE [FILE ...]``: validate sidecar files.

Each file is checked against the schema and the cross-reference rules, and, where its
STEP file is beside it, against that file's hash. Exit status 0 when every file passes,
1 otherwise. Nothing is opened in a CAD kernel, so faces are not resolved here."""
from __future__ import annotations

import argparse
import sys

from . import SidecarError, check_step_file, load, step_path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ankusdrive_analysis.sidecar",
                                 description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+", help="sidecar JSON files")
    ap.add_argument("--no-step", action="store_true",
                    help="skip the STEP hash check")
    args = ap.parse_args(argv)
    failed = 0
    for name in args.files:
        try:
            doc = load(name)
        except SidecarError as exc:
            failed += 1
            print(f"FAIL {name}")
            for p in exc.problems:
                print(f"  {p['path'] or '/'}: {p['message']}")
            continue
        problems = [] if args.no_step else check_step_file(doc, step_path(doc, name))
        if problems:
            failed += 1
            print(f"FAIL {name}")
            for p in problems:
                print(f"  {p['path']}: {p['message']}")
        else:
            nb, nr = len(doc["geometry"]["bodies"]), len(doc["regions"])
            print(f"ok   {name} ({nb} bod{'y' if nb == 1 else 'ies'}, "
                  f"{nr} region{'' if nr == 1 else 's'}"
                  f"{'' if args.no_step else ', STEP hash matches'})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
