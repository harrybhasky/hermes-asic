"""tools/render_claims.py: placeholders are filled from evidence, missing evidence renders as PENDING (never a
number), unknown keys and stale files fail --check. Runs on a synthetic repository in a temporary directory, so
it does not depend on the real evidence files."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import render_claims as rc  # noqa: E402


def make_root(tmp_path, body):
    (tmp_path / "docs" / "writeup").mkdir(parents=True)
    (tmp_path / "docs" / "writeup" / "ch.md.src").write_text(body)
    (tmp_path / "census").mkdir()
    (tmp_path / "census" / "rtl_all.json").write_text(json.dumps({"pass": 6294, "programs": 6294, "cycles": 3000}))
    return tmp_path


def run(root, *args):
    return rc.main(["--root", str(root), *args])


def out(root, name="ch.md"):
    return (root / "docs" / "writeup" / name).read_text()


def test_filled_key_renders_value(tmp_path):
    root = make_root(tmp_path, "RTL: {{ev:census.rtl_all_pass}} of {{ev:census.rtl_all_total}}.\n")
    assert run(root) == 0
    assert "RTL: 6,294 of 6,294." in out(root)
    assert run(root, "--check") == 0


def test_missing_evidence_renders_pending_not_a_number(tmp_path):
    root = make_root(tmp_path, "Mutation: {{ev:mutation.score_pct}}.\n")
    assert run(root) == 0
    assert "Mutation: PENDING(mutation.score_pct)." in out(root)
    assert run(root, "--check") == 0          # pending is allowed and listed
    assert run(root, "--strict") == 1         # but not on submission day


def test_pending_key_fills_once_evidence_appears(tmp_path):
    root = make_root(tmp_path, "Mutation: {{ev:mutation.killed}} of {{ev:mutation.total}} ({{ev:mutation.score_pct}}).\n")
    assert run(root) == 0
    (root / "mutation").mkdir()
    total = {"mutants": 53, "compile_error": 1, "equivalent": 2, "killed": 43, "timeout": 2, "crash": 0,
             "survived": 5, "score_without_reset_rule": 88.0}
    (root / "mutation" / "results.json").write_text(json.dumps({"after": {"table": {"total": total}}}))
    assert run(root, "--check") == 1          # the rendered file is now stale
    assert run(root) == 0
    assert "Mutation: 45 of 50 (90.0 %)." in out(root)
    assert run(root, "--strict") == 0


def test_unknown_key_fails(tmp_path, capsys):
    root = make_root(tmp_path, "{{ev:census.no_such_key}}\n")
    assert run(root) == 1
    assert run(root, "--check") == 1
    assert "unknown key" in capsys.readouterr().err


def test_malformed_evidence_is_an_error_not_pending(tmp_path):
    root = make_root(tmp_path, "{{ev:mutation.killed}}\n")
    (root / "mutation").mkdir()
    (root / "mutation" / "results.json").write_text(json.dumps({"survivors": []}))
    assert run(root, "--check") == 1


def test_hand_edit_of_rendered_file_is_stale(tmp_path):
    root = make_root(tmp_path, "{{ev:census.rtl_all_pass}}\n")
    assert run(root) == 0
    p = root / "docs" / "writeup" / "ch.md"
    p.write_text(p.read_text().replace("6,294", "6,300"))
    assert run(root, "--check") == 1


def test_orphan_rendered_file_fails(tmp_path):
    root = make_root(tmp_path, "x\n")
    assert run(root) == 0
    (root / "docs" / "writeup" / "old.md").write_text("typed by hand\n")
    assert run(root, "--check") == 1


def test_evidence_index_lists_every_key(tmp_path):
    root = make_root(tmp_path, "{{ev:census.rtl_all_pass}} {{ev:formal.proved}}\n")
    assert run(root) == 0
    idx = out(root, "EVIDENCE.md")
    assert "`census.rtl_all_pass`" in idx and "| filled |" in idx
    assert "`formal.proved`" in idx and "PENDING(formal.proved)" in idx


def test_pd_history_value_must_be_in_its_quote(tmp_path):
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "pd_history.json").write_text(json.dumps({
        "ok": {"value": "31.5 ns", "commit": "0" * 40, "quote": "about 31.5 ns at the slow corner"},
        "bad": {"value": "30 ns", "commit": "0" * 40, "quote": "about 31.5 ns at the slow corner"},
    }))
    s = rc.Sources(tmp_path)
    assert rc._pd(s, "ok") == "31.5 ns"       # no git history here: the quote is not checked against a commit
    with pytest.raises(rc.EvidenceError):
        rc._pd(s, "bad")


def test_formatting():
    assert rc.n(7321) == "7,321"
    assert rc.pct(6294, 7321) == "86.0 %"
    with pytest.raises(rc.EvidenceError):
        rc.n(1.5)
