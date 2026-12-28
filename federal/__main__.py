"""The command line: python -m federal install | scan | serve | stats"""

import argparse
import json
import logging
import os
import sys
from collections import Counter
from pathlib import Path

from federal import __version__
from federal.engine import CLEAR, FLAGGED, INCOMPLETE, REVIEW, Engine
from federal.isolation import IsolatedEngine
from federal.models import FIRST, SECOND, SPECS, ModelUnavailable, install
from federal.pictures import MAX_BYTES, UnreadablePicture
from federal.server import Server
from federal.store import Store

SUFFIXES = {".png", ".apng", ".jpg", ".jpeg", ".webp", ".gif"}


def database():
    return Path(os.environ.get("FEDERAL_DATA") or Path.home() / ".federal" / "federal.db")


def installing(options):
    for name in options.models or (FIRST, *SECOND):
        spec = SPECS[name]
        print(f"{name}: {spec.size / 1e6:.0f} MB from {spec.repo} ({spec.licence})", flush=True)
        print(f"  Ready in {install(name)}")


def found(names):
    """The files that were named, and the pictures inside any folders."""
    for path in map(Path, names):
        if path.is_dir():
            yield from sorted(file for file in path.rglob("*") if file.suffix.lower() in SUFFIXES and file.is_file())
        else:
            yield path


def scanning(options):
    engine, counts = Engine.installed(), Counter()
    for path in found(options.files):
        try:
            if path.stat().st_size > MAX_BYTES:
                raise UnreadablePicture("The file is too large.")
            result = engine.scan(path.read_bytes())
        except (UnreadablePicture, OSError) as problem:
            counts["not checked"] += 1
            why = problem.strerror or str(problem) if isinstance(problem, OSError) else str(problem)
            print(json.dumps({"file": str(path), "error": why}) if options.json else f"{path.name}: not checked · {why}")
            continue
        counts[result.decision] += 1
        if options.json:
            print(json.dumps({"file": str(path), **result.as_dict()}))
            continue
        why = f" · {result.category} {result.confidence:.0%}" if result.category else ""
        moving = f" · frame {result.frame + 1} of {result.frames}" if result.category and result.frames > 1 else ""
        print(f"{path.name}: {result.decision}{why}{moving} · {result.ms:.0f} ms"
              + ("" if result.complete else " · not every frame was covered"))
    if not counts:
        sys.exit("There are no pictures there.")
    if not options.json and counts.total() > 1:
        order = (CLEAR, INCOMPLETE, REVIEW, FLAGGED, "not checked")
        print(" · ".join(f"{counts[name]} {name}" for name in order if counts[name]))
    if counts["not checked"]:
        sys.exit(1)


def serving(options):
    token = os.environ.get("FEDERAL_TOKEN", "")
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    engine = IsolatedEngine(Store(database()), workers=options.workers)
    try:
        server = Server((options.host, options.port), engine, token, at_once=options.workers)
    except ValueError as problem:
        sys.exit(f"{problem} Set it in FEDERAL_TOKEN.")
    status = engine.status()
    print(f"Listening on http://{options.host}:{server.server_port} · {status['state']}", flush=True)
    for problem in status["problems"]:
        print(f"  {problem}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.close()
        engine.store.close()


def counting(options):
    for name, amount in Store(database()).stats(options.scope, options.days).items():
        print(f"{name.replace('_', ' ')}: {'-' if amount is None else amount}")


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="federal", description="Checks pictures on your own machine.")
    parser.add_argument("--version", action="version", version=f"Federal {__version__}")
    parts = parser.add_subparsers(required=True)
    part = parts.add_parser("install", help="download the models that aren't here yet")
    part.add_argument("models", nargs="*", choices=[*SPECS], metavar="model", help=f"any of: {', '.join(SPECS)}")
    part.set_defaults(run=installing)
    part = parts.add_parser("scan", help="check pictures, or folders of them")
    part.add_argument("files", nargs="+")
    part.add_argument("--json", action="store_true")
    part.set_defaults(run=scanning)
    part = parts.add_parser("serve", help="run the HTTP API")
    part.add_argument("--host", default="127.0.0.1")
    part.add_argument("--port", type=int, default=8791)
    part.add_argument("--workers", type=int, choices=range(1, 9), default=2, metavar="1-8",
                      help="how many pictures to check at once, each in its own process (normally 2)")
    part.set_defaults(run=serving)
    part = parts.add_parser("stats", help="show the counts")
    part.add_argument("--scope")
    part.add_argument("--days", type=int, choices=range(1, 91), metavar="1-90")
    part.set_defaults(run=counting)
    options = parser.parse_args(arguments)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # File names can have letters this terminal can't show.
    try:
        options.run(options)
    except (ModelUnavailable, UnreadablePicture, OSError, ValueError) as problem:
        sys.exit(str(problem))


if __name__ == "__main__":
    main()
