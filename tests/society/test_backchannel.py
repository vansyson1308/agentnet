"""The back-channel (backchannel.py, AgentEcho arXiv 2612.24280): each fact reaches the decider once.

Pure tests (no database), plus the design-review Governor brief built from a review row."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

from services.registry.app.society import backchannel, design_review
from services.registry.app.society.backchannel import FINGERPRINT_BYTES, filter_positions, fingerprint, normalize, relay

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_fingerprint_is_the_papers_8_byte_sha256_prefix_over_normalized_text():
    import hashlib

    assert fingerprint("Add a test") == hashlib.sha256(b"Add a test").digest()[:8]
    assert len(fingerprint("x")) == FINGERPRINT_BYTES
    # the same sentence re-typed is the same unit; a paraphrase is not
    assert fingerprint("  Add a   test. ") == fingerprint("Add a test")
    # case is kept: a reviewer correcting a literal is not an echo
    assert fingerprint("Accept only role 'admin'") != fingerprint("Accept only role 'ADMIN'")
    assert fingerprint("\uff21dd a test") == fingerprint("Add a test")  # NFKC: full-width A
    assert fingerprint("add one test") != fingerprint("add a test")
    assert normalize(None) == "" and normalize("  - ") == ""


def test_relay_keeps_only_what_the_decider_lacks_and_no_earlier_speaker_sent():
    held = ["shared fact one", "shared fact two"]
    speakers = [("a", ["shared fact one", "hidden A", "shared fact two"]),
                ("b", ["shared fact one.", "hidden A", "hidden B", "hidden B"]),
                ("c", ["shared fact two"])]
    r = relay(held, speakers)
    assert r.kept == {"a": ["hidden A"], "b": ["hidden B"], "c": []}
    assert r.echoed == {"a": {"held": 2}, "b": {"held": 1, "a": 1, "b": 1}, "c": {"held": 1}}
    s = r.stats()
    assert (s["sent"], s["kept"], s["held_by_decider"], s["sent_before"]) == (8, 2, 4, 2)
    assert s["echo_share"] == 0.75
    assert s["bytes_kept"] < s["bytes_sent"]
    # the reverse channel: before each speaker, 8 bytes per fingerprint the decider has (2, 3, 4)
    assert s["fingerprint_bytes"] == FINGERPRINT_BYTES * (2 + 3 + 4)


def test_relay_loses_no_unit_every_distinct_unit_reaches_the_decider_once():
    held = ["s1", "s2", "s3"]
    speakers = [(f"w{i}", ["s1", "s2", "s3", f"h{i}"]) for i in range(16)]
    r = relay(held, speakers)
    received = [u for name, _ in speakers for u in r.kept[name]]
    assert sorted(received) == sorted(f"h{i}" for i in range(16))  # each hidden fact once, no shared fact
    assert r.stats()["echo_share"] == round(48 / 64, 4)
    assert relay([], []).stats()["echo_share"] == 0.0


PROPOSAL = {"approach": "extend parse_bool with yes/on", "files": ["src/textutil.py"], "proof": "a new test fails on base",
            "risks": ["callers relying on 'yes' -> False"], "acceptance_tests": ["tests/acceptance/test_parse_bool_regression.py"],
            "test_first": [{"path": "tests/test_textutil.py", "content": "..."}], "unchanged": [{"path": "README.md", "reason": "no docs change"}]}


def test_proposal_units_are_what_the_governor_already_holds():
    units = backchannel.proposal_units(PROPOSAL)
    assert "extend parse_bool with yes/on" in units and "callers relying on 'yes' -> False" in units
    assert "tests/test_textutil.py" in units and "README.md" in units and "no docs change" in units
    assert "..." not in units  # test_first content is not a holding
    assert backchannel.proposal_units(None) == []


def test_positions_as_the_governor_reads_them_each_point_once_other_fields_untouched():
    positions = {"scout": {"stance": "support", "points": ["callers relying on 'yes' -> False", "worth doing: O3 moves", "The proof is specific"], "agent": "S"},
                 "qa": {"stance": "concern", "points": ["The proof is specific.", "needs a failing case for 'on'"], "agent": "Q"},
                 "security": {"stance": "object", "points": ["callers relying on 'yes' -> False", "no new dependency"], "constraints": ["no new dependency"], "agent": "X"}}
    view, stats = filter_positions(positions, PROPOSAL)
    # security speaks first (its stance bars go), then qa, then scout
    assert view["security"] == {"stance": "object", "points": ["no new dependency"], "constraints": ["no new dependency"], "agent": "X", "echoed": {"proposal": 1}}
    assert view["qa"] == positions["qa"]
    assert view["scout"] == {"stance": "support", "points": ["worth doing: O3 moves"], "agent": "S", "echoed": {"proposal": 1, "qa": 1}}
    assert {r: v["stance"] for r, v in view.items()} == {r: p["stance"] for r, p in positions.items()}
    assert (stats["sent"], stats["kept"], stats["held_by_decider"], stats["sent_before"]) == (7, 4, 2, 1)
    # nothing posted is edited: the filter is a view
    assert positions["scout"]["points"][0] == "callers relying on 'yes' -> False"


def test_without_echo_the_view_is_exactly_the_old_one():
    positions = {"qa": {"stance": "support", "points": ["qa: the proof is specific"]}, "scout": {"stance": "silent", "points": [], "by": "runtime"}}
    view, stats = filter_positions(positions, PROPOSAL)
    assert view == positions
    assert stats["echo_share"] == 0.0


def test_the_governor_brief_carries_the_filtered_positions_and_structural_echo_counts():
    review = {"proposal": PROPOSAL, "positions": {
        "qa": {"stance": "support", "points": ["a new test fails on base", "cover 'on' too"]},
        "security": {"stance": "support", "points": ["cover 'on' too"], "constraints": []}}}
    brief = design_review._governor_brief(review, "all reviewers spoke")
    data = brief["positions"]["data"]
    assert brief["positions"]["_untrusted"] is True
    assert data["security"] == {"stance": "support", "points": ["cover 'on' too"]}  # the wake shape is unchanged
    assert data["qa"] == {"stance": "support", "points": [], "echoed": {"proposal": 1, "security": 1}}
    assert brief["stances"] == {"qa": "support", "security": "support"} and brief["missing"] == ["scout"]
    echo = brief["backchannel"]
    assert (echo["sent"], echo["kept"], echo["echo_share"]) == (3, 1, round(2 / 3, 4))
    assert not any(isinstance(v, str) and len(v) > 20 for v in echo.values()), "structural counts only"


def test_echo_bench_runs_on_a_tiny_hidden_profile_set(tmp_path):
    tasks = [{"id": 1, "shared_information": ["s1", "s2", "s3"], "hidden_information": ["h1", "h2"]},
             {"id": 2, "shared_information": ["t1", "t2"], "hidden_information": ["k1", "k2", "k3"]}]
    path = tmp_path / "benchmark.json"
    path.write_text(json.dumps(tasks))
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "bench" / "echo.py"), "--hiddenbench", str(path), "--agents", "4", "--json"],
                         capture_output=True, text=True, check=True, cwd=ROOT)
    rows = json.loads(out.stdout)
    (row,) = rows
    assert row["agents"] == 4 and row["tasks"] == 2
    assert row["default"]["hidden_reached"] == row["backchannel"]["hidden_reached"] == 1.0
    assert row["backchannel"]["echo_share"] == 0.0 and row["default"]["echo_share"] > 0.5
    assert row["backchannel"]["shared_copies_per_hidden"] < row["default"]["shared_copies_per_hidden"]
