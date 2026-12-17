"""Compare two runs of tools/bench_large.py: the base branch's and this one's.

    python tools/bench_compare.py BEFORE.json AFTER.json [--summary FILE]

Prints a table of every interaction under every load, before and after
(medians and 95th percentiles, in milliseconds), and appends it to *FILE*
(the Actions job summary) when given. A shared CI machine is noisy, so only
what is plainly worse fails the run (exit 1):

* an interaction that answered with an error after and not before;
* a 95th percentile over its 5.7 target (bench_large.TARGETS) after and not before;
* a median more than :data:`SLOWER` times the one before *and* more than
  :data:`MARGIN_MS` slower: a doubling of 2 ms is noise, of 400 ms is not.

The Tests workflow runs both on the same machine, one after the other.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_large import TARGETS  # noqa: E402

SLOWER = 2.0
MARGIN_MS = 75.0


def _results(run: dict) -> dict[tuple[str, str], dict]:
    return {(load["load"], name): numbers
            for load in run.get("loads", []) for name, numbers in load["results"].items()}


def compare(before: dict, after: dict) -> tuple[list[str], list[str]]:
    """The table's lines, and what plainly got worse."""
    old, new = _results(before), _results(after)
    lines = ["| load | interaction | median before | median after | p95 before | p95 after | |",
             "| --- | --- | ---: | ---: | ---: | ---: | --- |"]
    worse: list[str] = []
    for key in sorted(new):
        load, name = key
        a = new[key]
        b = old.get(key)
        mark = ""
        if b is None:
            mark = "new"
        else:
            target = TARGETS.get(name)
            if a["errors"] and not b["errors"]:
                worse.append(f"{load} {name}: {a['errors']} errors")
                mark = "errors"
            elif target and a["p95_ms"] > target >= b["p95_ms"]:
                worse.append(f"{load} {name}: p95 {a['p95_ms']} ms is over its {target} ms target")
                mark = "over target"
            elif a["median_ms"] > SLOWER * b["median_ms"] and a["median_ms"] - b["median_ms"] > MARGIN_MS:
                worse.append(f"{load} {name}: median {b['median_ms']} -> {a['median_ms']} ms")
                mark = "slower"
        cells = [load, name,
                 f"{b['median_ms']:.1f}" if b else "", f"{a['median_ms']:.1f}",
                 f"{b['p95_ms']:.1f}" if b else "", f"{a['p95_ms']:.1f}", mark]
        lines.append("| " + " | ".join(cells) + " |")
    return lines, worse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    before = json.loads(args.before.read_text(encoding="utf-8"))
    after = json.loads(args.after.read_text(encoding="utf-8"))
    lines, worse = compare(before, after)
    text = "\n".join([f"### Large-library speed, {after.get('size', 0):,} items", "", *lines, ""])
    if worse:
        text += "\n**Plainly slower:**\n\n" + "\n".join(f"- {w}" for w in worse) + "\n"
    print(text)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as out:
            out.write(text + "\n")
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(main())
