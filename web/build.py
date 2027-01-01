#!/usr/bin/env python3
"""Build the static playground: copy web/static and the repo's own Python tools into web/dist.

    python web/build.py              # write web/dist
    python web/build.py --serve      # ... and serve it on http://localhost:8000
    python web/build.py --check      # fail if web/dist is missing or differs from the repo files

The tools are copied byte for byte (never patched) and listed with their SHA-256 in dist/manifest.json, which
is also what the page reads to know which files to load into Pyodide.
"""
import argparse
import functools
import hashlib
import http.server
import json
import pathlib
import shutil
import subprocess
import sys

WEB = pathlib.Path(__file__).resolve().parent
ROOT = WEB.parent
DIST = WEB / "dist"

TOOLS = [
    "tools/kairos/__init__.py",
    "tools/kairos/isa_tables.py",
    "tools/kairos/asm.py",
    "tools/kairos/disasm.py",
    "tools/kairos/model.py",
    "tools/pio2kairos.py",
    "tools/pio_ref.py",
    "tools/pio_cosim.py",
    "tools/pio_corpus.py",      # setups, stimulus and device models behind the "Example" menu
]


def sources():
    """Repo files that go to dist/py/<same path>."""
    return TOOLS + sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "examples" / "pio").glob("*.pio"))


def commit():
    """Short commit id, with '+' if a copied file has uncommitted changes."""
    def git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, check=True).stdout.strip()
    try:
        return git("rev-parse", "--short", "HEAD") + ("+" if git("status", "--porcelain", "--", *sources()) else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def build():
    if DIST.exists():
        shutil.rmtree(DIST)
    shutil.copytree(WEB / "static", DIST)
    files = {}
    for rel in sources():
        dst = DIST / "py" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)
        files[rel] = hashlib.sha256(dst.read_bytes()).hexdigest()
    (DIST / "manifest.json").write_text(json.dumps({"commit": commit(), "files": files}, indent=1) + "\n")
    print(f"web/dist: {len(files)} repo files copied")


def check():
    bad = [r for r in sources() if not (DIST / "py" / r).is_file()
           or (DIST / "py" / r).read_bytes() != (ROOT / r).read_bytes()]
    for r in bad:
        print(f"stale or missing in web/dist: {r}", file=sys.stderr)
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    if args.check:
        return check()
    build()
    if args.serve:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(DIST))
        print(f"http://localhost:{args.port}")
        try:
            http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler).serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
