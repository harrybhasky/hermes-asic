#!/usr/bin/env python3
"""Draw the held-out protocols from POOL.md using a public drand beacon round fixed in advance.

    python heldout/draw.py            # fetch the committed round from drand and print the draw
    python heldout/draw.py --randomness <hex>   # offline, with the round's randomness given by hand

The draw is a deterministic function of the round's randomness only: every pool row gets the key
SHA-256(randomness || ":" || id), and the N rows with the smallest keys are drawn.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CHAIN = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"  # drand quicknet
ROUND = 35434612  # 2027-01-05 00:00:00 UTC
N = 10
POOL_SHA256 = "cac83563ae8912a46b499a7ee8027788910fa0089c278b54b26ce444e5eaf404"


def pool_ids(text):
    return [m.group(1) for m in re.finditer(r"^\|\s*\d+\s*\|\s*([a-z0-9_]+)\s*\|", text, re.M)]


def draw(randomness_hex, ids, n=N):
    key = lambda i: hashlib.sha256(bytes.fromhex(randomness_hex) + b":" + i.encode()).hexdigest()
    return sorted(ids, key=key)[:n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--randomness")
    a = ap.parse_args()
    raw = open(os.path.join(HERE, "POOL.md"), "rb").read()
    got = hashlib.sha256(raw).hexdigest()
    if got != POOL_SHA256:
        sys.exit(f"POOL.md changed since the commitment: {got} != {POOL_SHA256}")
    ids = pool_ids(raw.decode())
    assert len(ids) == len(set(ids)) == 30, ids
    rnd = a.randomness
    if rnd is None:
        url = f"https://api.drand.sh/{CHAIN}/public/{ROUND}"
        rnd = json.load(urllib.request.urlopen(url, timeout=30))["randomness"]
    print(f"drand quicknet round {ROUND} randomness {rnd}")
    for k, i in enumerate(draw(rnd, ids), 1):
        print(f"{k:2d}. {i}")


if __name__ == "__main__":
    main()
