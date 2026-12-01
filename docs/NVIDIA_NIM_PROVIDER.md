# Running the Society on NVIDIA NIM (Nemotron)

NVIDIA NIM serves Nemotron over an OpenAI-compatible `/chat/completions` API: hosted at
`https://integrate.api.nvidia.com/v1` (build.nvidia.com, NVIDIA Inception) or self-hosted on our own GPUs later. The
Society reaches it through the existing `openai_compatible` adapter. The `nvidia` capability profile adds only the
request fields NVIDIA documents for Nemotron 3:

| Setting | Sent to NIM |
|---|---|
| `SOCIETY_MODEL_THINKING_MODE=disabled` or `SOCIETY_MODEL_REASONING_EFFORT=none` | `chat_template_kwargs={"enable_thinking": false}` |
| `SOCIETY_MODEL_THINKING_MODE=enabled` or effort `high` | `chat_template_kwargs={"enable_thinking": true}` |
| effort `low` | `chat_template_kwargs={"enable_thinking": true, "low_effort": true}` |
| `SOCIETY_MODEL_REASONING_BUDGET=N` (thinking on) | `reasoning_budget=N` |
| `auto` + `auto` | nothing (model default) |

Efforts `medium`, `xhigh` and `max` cannot be expressed by the Nemotron chat template, so the worker refuses them.
The reasoning text (`reasoning_content` or `reasoning`) is checked for presence only. It is never kept, logged or
parsed for intents.

## Railway: society-worker service (staging)

The `NVIDIA_API_KEY` variable holds the key; the Society reads it through a reference, so the key is set in one place.

| Variable | Value | Why |
|---|---|---|
| `NVIDIA_API_KEY` | your `nvapi-…` key | pasted by the owner; never commit it |
| `SOCIETY_MODEL_PROVIDER` | `openai_compatible` | NIM is OpenAI-compatible |
| `SOCIETY_MODEL_CAPABILITY_PROFILE` | `nvidia` | the Nemotron request fields above |
| `SOCIETY_MODEL_BASE_URL` | `https://integrate.api.nvidia.com/v1` | hosted NIM (a self-hosted NIM: its `/v1` URL) |
| `SOCIETY_MODEL_API_KEY` | `${{NVIDIA_API_KEY}}` | Railway reference to the variable above |
| `SOCIETY_MODEL_NAME` | `nvidia/nemotron-3.5-lightning-30b-a3b` | FAST tier (fast, cheap MoE) |
| `SOCIETY_MODEL_STRONG_NAME` | `nvidia/nemotron-3-ultra-550b-a55b` | STRONG tier (router.py escalations) |
| `SOCIETY_MODEL_OUTPUT_FORMAT` | `json_object` | `auto` also works: it probes `json_schema` once and falls back |
| `SOCIETY_MODEL_THINKING_MODE` | `disabled` | start here: the canary probe and structured runs stay inside the output budget |
| `SOCIETY_MODEL_REASONING_EFFORT` | `auto` | a Claude value such as `medium` is refused on this profile |
| `SOCIETY_MODEL_USD_PER_1K_INPUT` / `_OUTPUT` | e.g. `0.0001` / `0.0004` | the hosted trial bills nothing, but a nominal price keeps every spend cap and loop breaker meaningful |

To turn thinking on later (better quality on hard stories), set `SOCIETY_MODEL_THINKING_MODE=enabled`,
`SOCIETY_MODEL_REASONING_BUDGET=4096` and `SOCIETY_MODEL_MAX_OUTPUT_TOKENS=16000`. Thinking tokens share the output
budget, and the worker refuses a budget that leaves no room for the answer.

Delete the Claude-only variables `SOCIETY_MODEL_REFUSAL_FALLBACK` and `SOCIETY_MODEL_CACHE_TTL` if they are set. They
are ignored on this provider.

On the registry service set only `SOCIETY_MODEL_PROVIDER=openai_compatible`. It mirrors the flag for
`/v1/society/status` and never holds the key. Never put `NVIDIA_API_KEY` on `release-control`.

## Verify before the first live run

```bash
python -m app.society.canary preflight      # inside the society-worker container
```

`LIVE MODEL READY` means the key is safe, NIM answered a structured-output probe, and `request_fields` shows
`chat_template_kwargs`. If thinking is on and the probe reports `output_truncated`, the hint names the budget to lower.

## Limits to know

* **Hosted endpoints are for trial and development.** NVIDIA's API Trial Terms apply. Production use needs a self-hosted
  NIM (NVIDIA AI Enterprise, 90-day trial available through Inception). Only `SOCIETY_MODEL_BASE_URL` changes.
* **Rate limits.** A 429 from the hosted endpoint is retried within `SOCIETY_MODEL_REQUEST_RETRIES` like any provider.
  Keep `SOCIETY_MAX_RUNS_PER_HOUR` modest on the trial tier.
* **Licence.** Nemotron models ship under NVIDIA's open model licences; the exact one is on each model card. Check the
  card before switching model names.

## Rollback

The provider is configuration only. To go back to Claude, apply the variables in `docs/CLAUDE_PROVIDER.md`:
`SOCIETY_MODEL_PROVIDER=anthropic`, Claude key, names and effort. Then delete `SOCIETY_MODEL_CAPABILITY_PROFILE`,
`SOCIETY_MODEL_BASE_URL` and `SOCIETY_MODEL_REASONING_BUDGET`.
