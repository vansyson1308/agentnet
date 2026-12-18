# Back-channel: each fact reaches the Governor once (AgentEcho)

Source: Huang et al., *More Agents, More Echo: Why LLM Multi-Agent Systems Overlook What Only
One Agent Knows*, arXiv 2612.24280 (15 Dec 2026). Reference code: github.com/EonHao/AgentEcho
(MIT). Nothing from it is vendored; `services/registry/app/society/backchannel.py` reimplements
the filtering rule (about 60 lines) and cites the reference files it follows.

## The problem

When several agents report to one decider, they spend their messages on what the decider
already holds, or on what an earlier speaker already said. The paper calls this *echo*. Each
extra copy of a shared fact is one more vote for it, so the decision follows what everyone
repeats and overlooks the fact only one agent knows (the "hidden profile" trap). Adding agents
makes it worse.

AgentNet's design review (`design_review.py`) has exactly this shape: Scout, QA and Security
each post points to the Governor, who already holds the Architect's proposal and decides.

## The rule

The decider's holdings are visible as 8-byte fingerprints (first 8 bytes of SHA-256). A speaker
relays only the units whose fingerprint the decider does not have yet; each relayed unit's
fingerprint joins the set. Speaking order is Security, QA, Scout (the first copy keeps the
attribution, and Security's stance is the one that bars `go`).

In AgentNet this is a **view filter**, deterministic and model-free:

- the Governor's wake (`design_review._governor_brief`) and its context during `deciding`
  (`design_review.context_view`) show each point once; a dropped point is counted per role as
  `echoed: {origin: n}` (origin `proposal` or the role that said it first);
- a revise round's feedback to the Architect is filtered the same way (it wrote the proposal);
- positions, minutes, history and the review thread (AgentChat) keep every point as posted;
- stances are never touched, and a role's entry is exactly `{stance, points}` when it had no echo;
- the wake carries structural counts (`backchannel: sent, kept, held_by_decider, sent_before,
  echo_share, bytes`) and the worker log has one `design_review ready ... echo_share=` line.

Matching is exact after normalization (whitespace, NFKC, surrounding punctuation). Case is kept: `ADMIN` and `admin` are different requirements.
Paraphrases are not matched: the paper's list form for reworded holdings needs a model and is not
implemented. The Governor's general inbox (`context._messages`) still lists the review thread.

## Measurements

### Ours: deterministic replay (`scripts/bench/echo.py`)

HiddenBench (Li, Naito and Shirado, 2026; MIT), 65 tasks, replayed through the design-review
shape (N - 1 workers report to one decider; every agent holds the shared facts, the hidden facts
go one per agent). Run on 18/12/2026 with the code in this PR:

```
python scripts/bench/echo.py --hiddenbench <AgentEcho checkout>/data/raw/hiddenbench/benchmark.json
```

| agents | condition   | units in | bytes in | fingerprint bytes | echo share | hidden facts reach decider | shared copies per hidden copy |
|-------:|-------------|---------:|---------:|------------------:|-----------:|---------------------------:|------------------------------:|
| 4      | default     | 14.43    | 1935.9   | 0                 | 80.0 %     | 100 %                      | 3.95                          |
| 4      | back-channel| 2.89     | 469.1    | 140.3             | 0 %        | 100 %                      | 0.99                          |
| 8      | default     | 29.82    | 3891.6   | 0                 | 90.3 %     | 100 %                      | 7.91                          |
| 8      | back-channel| 2.89     | 469.1    | 387.9             | 0 %        | 100 %                      | 0.99                          |
| 17     | default     | 64.43    | 8292.1   | 0                 | 95.5 %     | 100 %                      | 16.8                          |
| 17     | back-channel| 2.89     | 469.1    | 945.1             | 0 %        | 100 %                      | 0.99                          |

Per decision. "default" relays everything each worker holds. This measures the decider's
input, not decision accuracy: no live model was run.

### The authors' (not re-run here)

HiddenBench, 65 tasks, share of votes for the correct option:

| model          | default | back-channel |
|----------------|--------:|-------------:|
| Ministral 3 3B | 33.5 %  | 73.9 %       |
| Gemma 4 E4B    | 30.0 %  | 93.8 %       |
| GPT-6 Luna     | 34.7 %  | 96.8 %       |
| Qwen3.6-Plus   | 20.7 %  | 96.6 %       |

With 17 Gemma agents the default falls to about 10 %; the back-channel stays above 91 %.

### Not measured yet

Live design reviews on staging: the effect on Governor decisions (Nemotron) shows up in the
`design_review ready ... echo_share=` log lines and the `backchannel` counts in each
`design_review.ready` wake once `SOCIETY_DESIGN_REVIEW_ENABLED` is on.
