#!/usr/bin/env python3
"""The large-library numbers: what a family waits for on a 200,000-item library,
idle and while the second copy is copying or being checked.

    python tools/bench_large.py --keep ~/bench-large           # build once, measure
    python tools/bench_large.py --state ~/bench-large/state    # measure again
    python tools/bench_large.py --state … --json after.json --samples 30

The library is made up (tools/bench_app.py's ``made_up_index``: rows, faces,
people, descriptions and bursts, no originals), apart from ``--copy-files``
real files written at the places of that many rows, which is what the second
copy copies and reads back during the "copy" and "verify" loads. Each load is
measured in a process of its own, so its peak memory is its own:

``idle``
    nothing else running.
``copy``
    the second copy (storage/mirror.py, the real engine) copying those files
    to another folder, over and over, in the same process as the apps.
``verify``
    the second copy reading every copied file back and comparing it.

Every interaction is asked ``--samples`` times. What each stands for:

``warm_home``      Home opened again: the gallery's first 120 (answered from
                   the browser's tag, a 304), the 24 oldest, and On this day.
``gallery_open``   the gallery's first piece (25,000) with the server's
                   remembered answers forgotten, as after a restart.
``search``         a word search, a year search and the suggestions, cold.
``navigation``     the viewer going to the next photograph: its details and
                   its thumbnail (the server side of a cached step).
``after_change``   the slow pages asked for right after somebody hid a
                   photograph (every remembered answer is out of date then):
                   Then and now, Young faces, a person's face suggestions,
                   the stacked gallery and the facets.

Medians, 95th percentiles, the slowest, errors and the process's peak
memory (VmHWM) are printed, and written as JSON with ``--json``.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS.parent))
sys.path.insert(0, str(TOOLS))

#: Targets from the 5.7 plan, in milliseconds (the 95th percentile is held to them).
TARGETS = {"warm_home": 1000, "gallery_open": 2000, "search": 500, "navigation": 150}

SEARCHES = ("/api/assets?limit=200&q=beach", "/api/assets?limit=200&q=2019",
            "/api/suggest?q=ma", "/api/assets?limit=200&q=wedding%20garden",
            "/api/assets?limit=200&q=temple", "/api/suggest?q=ri")


def _peak_kb() -> int:
    """The most memory this process has held (VmHWM), in kB; ru_maxrss elsewhere."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak


def _rss_kb() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def _summary(times: list[float], errors: int) -> dict:
    ms = sorted(t * 1000 for t in times)
    p95 = ms[min(len(ms) - 1, max(0, round(0.95 * len(ms)) - 1))] if ms else 0.0
    return {"samples": len(ms), "median_ms": round(statistics.median(ms), 1) if ms else 0.0,
            "p95_ms": round(p95, 1), "max_ms": round(ms[-1], 1) if ms else 0.0,
            "errors": errors}


# -- the library ---------------------------------------------------------------

def give_real_files(state: Path, count: int) -> tuple[str, list[tuple[str, str]]]:
    """*count* real files of 1.5 MB in a library folder of their own beside the
    made-up one, indexed, for the second copy to copy and read back. Their
    folder is not one the gallery shows; the second copy is pointed at it
    alone (:class:`Load`), so it spends its time copying, as on a real
    library, not passing over 200,000 rows that have no file."""
    from ninaivu.storage import db
    conn = db.connect(state / "index.db")
    root = str(state.parent / "Copied")
    if db.get_meta(conn, "bench_real_files") != f"{root}:{count}":
        blob = os.urandom(1_500_000)
        template = dict(conn.execute("SELECT * FROM assets WHERE kind='picture' "
                                     "ORDER BY id LIMIT 1").fetchone())
        cols = [c for c in template if c not in ("id", "thumb")]
        with db._write_lock:                                    # noqa: SLF001
            conn.execute("DELETE FROM assets WHERE root = ?", (root,))
            for n in range(count):
                rel = f"{2000 + n % 20}/{1 + n % 12:02d}/IMG_{n:05d}.jpg"
                path = Path(root) / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(n.to_bytes(8, "big") + blob)
                st = path.stat()
                row = dict(template, root=root, rel_path=rel, filename=path.name,
                           folder=rel.rsplit("/", 1)[0], size=st.st_size, mtime=st.st_mtime,
                           dup_group=None)
                conn.execute(f"INSERT INTO assets ({', '.join(cols)}) VALUES "
                             f"({', '.join('?' for _ in cols)})", [row[c] for c in cols])
            db.set_meta(conn, "bench_real_files", f"{root}:{count}")
            conn.commit()
    return root, [(r[0], r[1]) for r in conn.execute(
        "SELECT root, rel_path FROM assets WHERE root = ?", (root,))]


# -- the loads -----------------------------------------------------------------

class Load:
    """The second copy, copying or checking, round and round, until stopped."""

    def __init__(self, services, kind: str, disk: Path, root: str = ""):
        self.services, self.kind, self.disk = services, kind, disk
        if root:
            # The second copy of the real files' folder alone (give_real_files).
            mirror = services.mirror
            mirror.__class__ = type("BenchMirror", (type(mirror),),
                                    {"roots": property(lambda _self: [root])})
        self.stop = threading.Event()
        self.rounds = 0
        self.files = 0
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"load-{kind}")

    def _reset(self) -> None:
        from ninaivu.storage import db
        mirror = self.services.mirror
        mirror.stop(join=True)
        shutil.rmtree(self.disk, ignore_errors=True)
        self.disk.mkdir(parents=True)
        conn = db.connect(self.services.cfg.db_path)
        with db._write_lock:                                    # noqa: SLF001
            for table in ("mirror_copies", "mirror_meta"):
                try:
                    conn.execute(f"DELETE FROM {table}")
                except Exception:                               # noqa: BLE001
                    pass
            conn.commit()
        mirror._stop.clear()                                    # noqa: SLF001

    def _once(self, job) -> None:
        mirror = self.services.mirror
        job()
        mirror.join()
        status = mirror.status()
        self.files += int(status.get("copied_this_run") or status.get("checked") or 0)

    def prepare(self) -> None:
        cfg = self.services.cfg
        cfg.mirror_dir, cfg.mirror_enabled = str(self.disk), True
        self._reset()
        if self.kind == "verify":
            self._once(self.services.mirror.start)

    def _run(self) -> None:
        mirror = self.services.mirror
        while not self.stop.is_set():
            if self.kind == "copy":
                self._once(mirror.start)
                if not self.stop.is_set():
                    self._reset()
            else:
                self._once(lambda: mirror.verify(daily=False))
            self.rounds += 1

    def start(self) -> None:
        if self.kind != "idle":
            self.prepare()
            self.thread.start()

    def finish(self) -> None:
        self.stop.set()
        if self.kind != "idle":
            self.services.mirror.stop(join=True)
            self.thread.join(60)


# -- the measuring --------------------------------------------------------------

def _forget() -> None:
    """Every answer the server remembers, as after a restart (the files stay
    in the system's cache)."""
    from ninaivu.api import api
    from ninaivu.storage import db
    with db._aggregates_lock:                                   # noqa: SLF001
        db._AGGREGATES.clear()                                  # noqa: SLF001
    with api._segment_cache_lock:                               # noqa: SLF001
        api._SEGMENT_CACHE.clear()                              # noqa: SLF001


def _get(client, path: str, headers: dict | None = None) -> tuple[float, int, object]:
    started = time.perf_counter()
    answer = client.get(path, headers=headers or {})
    answer.get_data()
    return time.perf_counter() - started, answer.status_code, answer


def measure(state: Path, load_kind: str, samples: int, disk: Path, root: str, real: int) -> dict:
    import bench_app
    from ninaivu.features.stacks import storage as stacks
    from ninaivu.storage import db

    services, home, console = bench_app.build_apps(state)
    services.cfg.young_faces = True
    services.cfg.then_and_now = True
    services.cfg.photo_stacks = True
    conn = db.connect(services.cfg.db_path)
    family = bench_app.signed_in(home, bench_app.FAMILY)
    admin = bench_app.signed_in(console, bench_app.ADMIN)
    person = conn.execute("SELECT person_id FROM faces WHERE person_id IS NOT NULL "
                          "GROUP BY person_id ORDER BY COUNT(*) DESC LIMIT 1").fetchone()[0]
    viewable = [int(r[0]) for r in conn.execute(
        "SELECT id FROM assets WHERE thumb IS NOT NULL AND kind='picture' ORDER BY id LIMIT 40")
        if family.get(f"/api/asset/{int(r[0])}").status_code == 200]
    flip = conn.execute("SELECT id FROM assets WHERE kind='picture' AND visibility=1 "
                        "AND stack_key IS NULL ORDER BY id DESC LIMIT 1").fetchone()[0]
    # Warmed once, as a server that has been up a while is.
    for path in ("/api/segments?limit=120", "/api/memories/on-this-day",
                 "/api/then-and-now", "/api/young-faces"):
        family.get(path).get_data()
    load = Load(services, load_kind, disk, root)
    load.start()
    time.sleep(2 if load_kind != "idle" else 0)
    results: dict[str, dict] = {}

    def run(name: str, step) -> None:
        times, errors = [], 0
        for n in range(samples):
            took, bad = step(n)
            times.append(took)
            errors += bad
        results[name] = _summary(times, errors)

    def warm_home(_n):
        first = family.get("/api/segments?limit=120")
        tag = first.headers.get("ETag", "")
        first.get_data()
        total, bad = 0.0, 0
        for path, headers in (("/api/segments?limit=120", {"If-None-Match": tag}),
                              ("/api/segments?kinds=picture&sort=date_asc&limit=24", None),
                              ("/api/memories/on-this-day", None)):
            took, status, _ = _get(family, path, headers)
            total += took
            bad += status not in (200, 304)
        return total, bad

    def gallery_open(_n):
        _forget()
        took, status, _ = _get(family, "/api/segments?limit=25000")
        return took, int(status != 200)

    def search(n):
        _forget()
        took, status, _ = _get(family, SEARCHES[n % len(SEARCHES)])
        return took, int(status != 200)

    def navigation(n):
        aid = viewable[n % len(viewable)]
        t1, s1, _ = _get(family, f"/api/asset/{aid}")
        t2, s2, _ = _get(family, f"/api/thumb/{aid}?s=1280")
        return t1 + t2, int(s1 != 200) + int(s2 not in (200, 404))

    slow_paths = ("/api/then-and-now", "/api/young-faces", f"/api/faces/suggestions/{person}",
                  "/api/segments?limit=25000", "/api/facets")
    slow: dict[str, list[float]] = {p: [] for p in slow_paths}
    slow_errors = {p: 0 for p in slow_paths}

    def after_change(n):
        # An admin hides a photograph and shows it again: every counter moves.
        with db._write_lock:                                    # noqa: SLF001
            conn.execute("UPDATE assets SET visibility = 3 - visibility WHERE id = ?", (flip,))
            conn.commit()
        # And it is the first gallery visit since: the stacks are looked at
        # again (they are at most every 15 seconds).
        stacks._last_try.clear()                                # noqa: SLF001
        total, bad = 0.0, 0
        for path in slow_paths:
            client = admin if "faces/suggestions" in path else family
            took, status, _ = _get(client, path)
            slow[path].append(took)
            slow_errors[path] += int(status != 200)
            total += took
            bad += int(status != 200)
        return total, bad

    rss_before = _rss_kb()
    run("warm_home", warm_home)
    run("gallery_open", gallery_open)
    run("search", search)
    run("navigation", navigation)
    run("after_change", after_change)
    for path, times in slow.items():
        results[f"after_change {path}"] = _summary(times, slow_errors[path])
    # Let anything the pages started in the background finish before the
    # memory is read, so it is counted.
    time.sleep(1)
    load.finish()
    with db._write_lock:                                        # noqa: SLF001
        conn.execute("UPDATE assets SET visibility = 1 WHERE id = ?", (flip,))
        conn.commit()
    return {"load": load_kind, "results": results, "peak_mb": round(_peak_kb() / 1024, 1),
            "rss_start_mb": round(rss_before / 1024, 1), "load_rounds": load.rounds,
            "load_files": load.files, "real_files": real}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--size", type=int, default=200_000)
    parser.add_argument("--keep", type=Path, help="build the library here and leave it")
    parser.add_argument("--state", type=Path, help="a state folder made by an earlier --keep")
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--loads", default="idle,copy,verify")
    parser.add_argument("--copy-files", type=int, default=2000)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--label", default="")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.child:
        disk = Path(tempfile.mkdtemp(prefix="ninaivu-bench-disk-"))
        try:
            root, files = give_real_files(args.state, args.copy_files)
            out = measure(args.state, args.child, args.samples, disk / "copy", root, len(files))
        finally:
            shutil.rmtree(disk, ignore_errors=True)
        print("BENCH-JSON " + json.dumps(out), flush=True)
        os._exit(0)

    if args.state is None:
        import bench_app
        work = args.keep or Path(tempfile.mkdtemp(prefix="ninaivu-bench-large-"))
        state = bench_app.made_up_index(work, args.size)
        from ninaivu.storage import db
        db.close_all()
    else:
        state = args.state
    give_real_files(state, args.copy_files)
    report = {"label": args.label, "machine": {
        "system": platform.platform(), "python": platform.python_version(),
        "cpus": os.cpu_count(), "processor": platform.processor() or platform.machine()},
        "size": args.size, "samples": args.samples, "loads": []}
    for kind in [k.strip() for k in args.loads.split(",") if k.strip()]:
        print(f"\n== {kind} ==", flush=True)
        done = subprocess.run(
            [sys.executable, __file__, "--state", str(state), "--child", kind,
             "--samples", str(args.samples), "--copy-files", str(args.copy_files)],
            capture_output=True, text=True, check=False)
        line = next((ln for ln in done.stdout.splitlines() if ln.startswith("BENCH-JSON ")), None)
        if line is None:
            print(done.stdout[-3000:], done.stderr[-3000:])
            return 1
        out = json.loads(line[len("BENCH-JSON "):])
        report["loads"].append(out)
        print(f"  peak memory {out['peak_mb']} MB (after start-up {out['rss_start_mb']} MB), "
              f"load rounds {out['load_rounds']}, files {out['load_files']:,}")
        print(f"  {'interaction':<46} {'median':>8} {'p95':>8} {'max':>8} {'err':>4}  target")
        for name, r in out["results"].items():
            target = TARGETS.get(name)
            mark = "" if target is None else f"{target} ms {'ok' if r['p95_ms'] <= target else 'OVER'}"
            print(f"  {name:<46} {r['median_ms']:8.1f} {r['p95_ms']:8.1f} {r['max_ms']:8.1f} "
                  f"{r['errors']:4d}  {mark}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
