"""Offline echo bench for the back-channel (services/registry/app/society/backchannel.py).

Replays hidden-profile tasks through the shape of the design review: N - 1 workers each
report to one decider (the Governor), who holds the shared facts and one hidden fact.
Every agent holds every shared fact; the hidden facts go one per agent (HiddenBench's
distribution, as in the AgentEcho reference code). Two conditions:

  default      each worker relays everything it holds (what an agent does unprompted);
  backchannel  each worker relays only what the decider lacks and no earlier worker sent
               (backchannel.relay -- the exact function the design review runs).

It is deterministic and model-free: it measures what the filter does to the decider's
input (echo share, units and bytes relayed, whether every hidden fact still arrives, and
how many copies of shared facts the decider holds per copy of a hidden fact). It does NOT
measure decision accuracy: that needs a live model (the paper reports it, see
docs/BACKCHANNEL.md).

    python scripts/bench/echo.py --hiddenbench <HiddenBench benchmark.json> [--agents 4,8,17] [--json]

HiddenBench (Li, Naito and Shirado, 2026; MIT): huggingface.co/datasets/YuxuanLi1225/HiddenBench,
also shipped in github.com/EonHao/AgentEcho under data/raw/hiddenbench/.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import sys
from typing import Any, Dict, List

ROOT = pathlib.Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("agentnet_backchannel", ROOT / "services/registry/app/society/backchannel.py")
backchannel = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = backchannel  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(backchannel)  # type: ignore[union-attr]


def load(path: str) -> List[Dict[str, Any]]:
    raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    raw = raw if isinstance(raw, list) else list(raw.values())
    return [{"id": t["id"], "shared": list(t["shared_information"]), "hidden": list(t["hidden_information"])} for t in raw]


def run_task(task: Dict[str, Any], agents: int, filtered: bool) -> Dict[str, Any]:
    n = max(agents, len(task["hidden"]))
    holdings = [task["shared"] + ([task["hidden"][i]] if i < len(task["hidden"]) else []) for i in range(n)]
    decider, workers = holdings[0], holdings[1:]
    r = backchannel.relay(decider, [(f"w{i}", w) for i, w in enumerate(workers)])
    s = r.stats()
    if filtered:  # what the decider receives: only units it lacked, each once
        received = [u for i in range(len(workers)) for u in r.kept[f"w{i}"]]
        sent, echo, size, fp = s["kept"], 0, s["bytes_kept"], s["fingerprint_bytes"]
    else:  # everything every worker holds
        received = [u for w in workers for u in w]
        sent, echo, size, fp = s["sent"], s["held_by_decider"] + s["sent_before"], s["bytes_sent"], 0
    at_decider = decider + received
    hidden = set(task["hidden"])
    shared_copies = sum(1 for u in at_decider if u not in hidden)
    hidden_copies = sum(1 for u in at_decider if u in hidden)
    return {"relayed": len(received), "echo": echo, "sent": sent, "bytes": size, "fingerprint_bytes": fp,
            "hidden_reached": len(hidden & set(at_decider)) / len(hidden) if hidden else 1.0,
            "shared_copies": shared_copies, "hidden_copies": hidden_copies}


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    t = len(rows)
    sent = sum(r["sent"] for r in rows)
    return {"units_per_decision": round(sum(r["relayed"] for r in rows) / t, 2),
            "bytes_per_decision": round(sum(r["bytes"] for r in rows) / t, 1),
            "fingerprint_bytes_per_decision": round(sum(r["fingerprint_bytes"] for r in rows) / t, 1),
            "echo_share": round(sum(r["echo"] for r in rows) / sent, 4) if sent else 0.0,
            "hidden_reached": round(sum(r["hidden_reached"] for r in rows) / t, 4),
            "shared_copies_per_hidden": round(sum(r["shared_copies"] for r in rows) / max(1, sum(r["hidden_copies"] for r in rows)), 2)}


def bench(tasks: List[Dict[str, Any]], agents: List[int]) -> List[Dict[str, Any]]:
    out = []
    for n in agents:
        out.append({"agents": n, "tasks": len(tasks),
                    "default": summarize([run_task(t, n, False) for t in tasks]),
                    "backchannel": summarize([run_task(t, n, True) for t in tasks])})
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--hiddenbench", required=True, help="HiddenBench benchmark.json")
    ap.add_argument("--agents", default="4,8,17", help="comma-separated agent counts (the decider included)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = bench(load(a.hiddenbench), [int(x) for x in a.agents.split(",") if x.strip()])
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    print(f"{'agents':>6} {'condition':<12} {'units':>7} {'bytes':>8} {'fp bytes':>8} {'echo':>6} {'hidden in':>9} {'shared/hidden':>13}")
    for row in rows:
        for cond in ("default", "backchannel"):
            s = row[cond]
            print(f"{row['agents']:>6} {cond:<12} {s['units_per_decision']:>7} {s['bytes_per_decision']:>8} {s['fingerprint_bytes_per_decision']:>8} "
                  f"{s['echo_share']:>6.1%} {s['hidden_reached']:>9.0%} {s['shared_copies_per_hidden']:>13}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
