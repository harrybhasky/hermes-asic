"""Schema and consistency checks for formal/results.json (written by formal/run_all.py)."""
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[1] / "formal" / "results.json"


def load():
    return json.loads(RESULTS.read_text())


def test_schema():
    r = load()
    for key, typ in [("proved", int), ("total", int), ("tool", str), ("commit", str), ("properties", list),
                     ("bmc_passed", int)]:
        assert isinstance(r[key], typ), key
    assert r["tool"].startswith("SymbiYosys ")
    assert len(r["commit"]) == 40
    for p in r["properties"]:
        assert set(p) >= {"name", "file", "mode", "depth", "status", "seconds"}
        assert p["mode"] in ("prove", "bmc")
        assert p["status"] in ("PASS", "FAIL", "UNKNOWN")
        assert isinstance(p["depth"], int) and p["depth"] > 0
        assert p["seconds"] is None or isinstance(p["seconds"], (int, float))
        assert (RESULTS.parent.parent / p["file"]).exists()


def test_counts_consistent():
    r = load()
    props = r["properties"]
    assert r["total"] == len(props)
    assert r["proved"] == sum(p["mode"] == "prove" and p["status"] == "PASS" for p in props)
    assert r["bmc_passed"] == sum(p["mode"] == "bmc" and p["status"] == "PASS" for p in props)
    assert len({p["name"] for p in props}) == len(props)
    # covers are vacuity guards and are never counted as properties
    assert all(c["mode"] == "cover" for c in r.get("covers", []))
