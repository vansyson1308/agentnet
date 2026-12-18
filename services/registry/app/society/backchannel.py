"""The back-channel: each fact reaches a decider once (AgentEcho).

Huang, Zhou, Li, Hong, Tan, Qin and Ren, "More Agents, More Echo: Why LLM
Multi-Agent Systems Overlook What Only One Agent Knows", arXiv 2612.24280
(Dec 2026); reference code github.com/EonHao/AgentEcho (MIT,
``src/echo/methods/backchannel.py``, ``harness/orchestrator_worker.py``).

The finding: when several agents report to one decider, they spend their
messages on what the decider already holds or what an earlier speaker already
said ("echo"). Each extra copy of a shared fact is one more vote for it, so the
decision follows what everyone repeats and overlooks what only one agent knows;
adding agents makes it worse. The paper's fix needs no training: the decider's
holdings are made visible as 8-byte fingerprints (first 8 bytes of SHA-256),
and a message relays only the units the decider lacks and no earlier speaker
relayed.

Here the speakers are the design-review reviewers (design_review.py) and the
decider is the Governor, who already holds the Architect's proposal. This is a
VIEW filter: it never edits what was posted (positions, minutes, history and
the review thread keep every point), it is deterministic (no model), and it
drops only a point whose normalized text equals one already held or already
relayed -- so no information is lost, only its repetition. Each dropped point
is counted against where its first copy came from (``echoed``), so the decider
still sees that a reviewer agreed, without the copy counting as new evidence.

Normalization (whitespace, Unicode NFKC, surrounding punctuation; never case) is a
little wider than the reference's ``text.strip()``: reviewers re-type the same
sentence. Paraphrases are NOT matched (the paper's list form for reworded
holdings needs a model; it is not implemented here).

Nothing here touches wallets, grants, secrets, risk or policy.
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

FINGERPRINT_BYTES = 8
#: the decider's own holdings are named by this origin in ``echoed``
DECIDER = "held"
_EDGE = " \t\r\n.,;:!?-*\u2022\"'`()[]"


def normalize(text: Any) -> str:
    # No case folding: role 'ADMIN' and role 'admin' are different requirements.
    s = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(s.split()).strip(_EDGE)


def fingerprint(text: Any) -> bytes:
    """The paper's phi(u): the first 8 bytes of SHA-256 of the (normalized) unit."""
    return hashlib.sha256(normalize(text).encode("utf-8")).digest()[:FINGERPRINT_BYTES]


@dataclass
class Relay:
    """What each speaker relays after filtering, and how much echo was removed."""

    kept: Dict[str, List[str]] = field(default_factory=dict)
    #: per speaker: origin of the first copy (a speaker name or ``DECIDER``) -> points dropped
    echoed: Dict[str, Dict[str, int]] = field(default_factory=dict)
    sent: int = 0
    held_by_decider: int = 0
    sent_before: int = 0
    bytes_sent: int = 0
    bytes_kept: int = 0
    fingerprint_bytes: int = 0

    @property
    def echo_share(self) -> float:
        """Share of the units speakers sent that the decider held or an earlier speaker had sent
        (the paper's echo share; 0 after filtering by construction)."""
        return round((self.held_by_decider + self.sent_before) / self.sent, 4) if self.sent else 0.0

    def stats(self) -> Dict[str, Any]:
        """Structural counts only (no text): safe for logs, wakes and metrics."""
        return {"sent": self.sent, "kept": sum(len(v) for v in self.kept.values()), "held_by_decider": self.held_by_decider,
                "sent_before": self.sent_before, "echo_share": self.echo_share, "bytes_sent": self.bytes_sent,
                "bytes_kept": self.bytes_kept, "fingerprint_bytes": self.fingerprint_bytes}


def relay(held: Iterable[Any], speakers: Sequence[Tuple[str, Sequence[Any]]]) -> Relay:
    """Filter ``speakers`` (in speaking order) against what the decider ``held``.

    The decider broadcasts the fingerprints of what it holds (and of each unit as it is
    relayed); a speaker keeps a unit only if its fingerprint is not among them. Within one
    speaker a repeated unit is also dropped. Order is kept."""
    out = Relay()
    origin: Dict[bytes, str] = {}
    for unit in held:
        if normalize(unit):
            origin.setdefault(fingerprint(unit), DECIDER)
    for name, units in speakers:
        # the reverse channel before this speaker: every fingerprint the decider has so far
        out.fingerprint_bytes += FINGERPRINT_BYTES * len(origin)
        keep: List[str] = []
        dropped: Dict[str, int] = {}
        for unit in units or []:
            text = str(unit)
            if not normalize(text):
                continue
            f = fingerprint(text)
            out.sent += 1
            out.bytes_sent += len(text.encode("utf-8"))
            first = origin.get(f)
            if first is None:
                origin[f] = name
                keep.append(text)
                out.bytes_kept += len(text.encode("utf-8"))
                continue
            if first == DECIDER:
                out.held_by_decider += 1
            else:
                out.sent_before += 1
            dropped[first] = dropped.get(first, 0) + 1
        out.kept[name] = keep
        if dropped:
            out.echoed[name] = dropped
    return out


def proposal_units(proposal: Mapping[str, Any] | None) -> List[str]:
    """What the Governor already holds of a design proposal (design_review.propose), unit by unit."""
    p = proposal or {}
    units: List[str] = [str(p[k]) for k in ("approach", "proof") if p.get(k)]
    for k in ("files", "risks", "acceptance_tests", "carries"):
        units += [str(x) for x in p.get(k) or []]
    for k in ("test_first", "unchanged"):
        for x in p.get(k) or []:
            units.append(str(x.get("path") if isinstance(x, Mapping) else x))
            if isinstance(x, Mapping) and x.get("reason"):
                units.append(str(x["reason"]))
    return units


#: speaking order for the filter: the first copy keeps the attribution, so the role whose
#: stance bars ``go`` speaks first (design_review: a Security object rules out go)
REVIEW_ORDER = ("security", "qa", "scout")


def filter_positions(positions: Mapping[str, Mapping[str, Any]] | None, proposal: Mapping[str, Any] | None) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Reviewer positions as the Governor should read them: each point once, and none it holds.

    Returns ``({role: position}, stats)``. Each position keeps every field as posted (stance,
    constraints, ...) with ``points`` filtered; it is exactly the posted position when nothing of
    it was echo, and gains ``echoed`` (origin -> count) only when a point was dropped."""
    positions = dict(positions or {})
    order = [r for r in REVIEW_ORDER if r in positions] + sorted(r for r in positions if r not in REVIEW_ORDER)
    r = relay(proposal_units(proposal), [(role, list((positions[role] or {}).get("points") or [])) for role in order])
    view: Dict[str, Dict[str, Any]] = {}
    for role, p in positions.items():
        entry: Dict[str, Any] = dict(p or {})
        entry["points"] = r.kept.get(role, [])
        if role in r.echoed:
            entry["echoed"] = {("proposal" if k == DECIDER else k): v for k, v in r.echoed[role].items()}
        view[role] = entry
    return view, r.stats()
