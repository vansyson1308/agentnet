"""Feature flags and limits for the Autonomous Society Runtime.

Everything dangerous defaults to OFF. Values are read from the environment
at call time (``get_settings()``) so tests can override with ``monkeypatch``
and ``reset_settings_cache()``; the worker reads them once at start-up and
again on every loop iteration for the cheap flags (enabled / budgets) so an
operator can pause the society by flipping ``SOCIETY_RUNTIME_ENABLED``.

Production autonomous deploy is not a setting — it is hard-coded OFF in v1
(``production_deploy_enabled`` is a read-only ``False``; setting the env var
logs a warning and is ignored). See docs/SOCIETY_RUNTIME.md.
"""

from __future__ import annotations

import logging
import os
import pathlib
import re
import socket
from dataclasses import dataclass, field, fields
from decimal import Decimal
from functools import lru_cache

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in _TRUE


class SocietyConfigError(RuntimeError):
    """Raised at startup for a configuration that must never run."""


def _strict() -> bool:
    """Outside development a malformed or out-of-range value is an error, not a
    silently clamped default (fail fast, never run with limits you did not set)."""
    return os.getenv("ENVIRONMENT", "development").strip().lower() != "development"


def _int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    try:
        val = int(raw) if raw not in (None, "") else default
    except ValueError:
        if _strict():
            raise SocietyConfigError(f"{name}={raw!r} is not an integer")
        logger.warning("society config: %s=%r is not an int; using %s", name, raw, default)
        val = default
    if val < minimum:
        if _strict():
            raise SocietyConfigError(f"{name}={val} is below the minimum {minimum}")
        logger.warning("society config: %s=%s is below the minimum %s; clamped", name, val, minimum)
    return max(minimum, val)


def _decimal(name: str, default: str) -> Decimal:
    raw = os.getenv(name)
    try:
        val = Decimal(raw) if raw not in (None, "") else Decimal(default)
    except Exception:  # noqa: BLE001
        if _strict():
            raise SocietyConfigError(f"{name}={raw!r} is not a number")
        logger.warning("society config: %s=%r is not a number; using %s", name, raw, default)
        val = Decimal(default)
    if val < 0:
        if _strict():
            raise SocietyConfigError(f"{name}={val} must not be negative")
        logger.warning("society config: %s=%s is negative; clamped to 0", name, val)
    return max(Decimal("0"), val)


def _detect_repo_root() -> str:
    """Best-effort repo root: walk up from this file until a .git dir is found."""
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists():
            return str(parent)
    return str(here.parents[3]) if len(here.parents) > 3 else str(here.parent)


PROMPT_VERSION = "society-v1"

MODEL_PROVIDERS = ("scripted", "openai_compatible", "anthropic", "fake")
# Providers that call a real model (NO FAKE AUTONOMY: only these count as live).
LIVE_PROVIDERS = ("openai_compatible", "anthropic")
OUTPUT_FORMATS = ("auto", "json_object", "json_schema")
# Provider request-capability profile (Phase 4.1, ADR-0007). It decides which
# provider-specific request fields the OpenAI-compatible adapter may send:
#   generic  — plain OpenAI-compatible: never a ``thinking`` field;
#              ``reasoning_effort`` only when explicitly configured;
#   deepseek — DeepSeek's documented thinking toggle
#              (``thinking={"type": "enabled"|"disabled"}``) plus
#              ``reasoning_effort`` (none|low|high|max);
#   anthropic — Claude Messages API (``SOCIETY_MODEL_PROVIDER=anthropic`` only):
#              adaptive thinking (``thinking={"type": "adaptive"}``) and
#              ``output_config.effort`` (low|medium|high|xhigh|max);
#   nvidia    — NVIDIA NIM / build.nvidia.com (Nemotron 3 family): the
#              documented chat-template toggle
#              (``chat_template_kwargs={"enable_thinking": bool}``, plus
#              ``"low_effort": true`` for effort ``low``) and the optional
#              ``reasoning_budget`` cap on thinking tokens.
CAPABILITY_PROFILES = ("generic", "deepseek", "anthropic", "nvidia")
# ``auto`` never sends a thinking field (the provider's default applies).
THINKING_MODES = ("auto", "disabled", "enabled")
# ``auto`` never sends ``reasoning_effort``; ``none`` disables reasoning
# where the provider supports that spelling (DeepSeek documents it).
REASONING_EFFORTS = ("auto", "none", "low", "medium", "high", "xhigh", "max")
DEEPSEEK_REASONING_EFFORTS = ("auto", "none", "low", "high", "max")
ANTHROPIC_REASONING_EFFORTS = ("auto", "low", "medium", "high", "xhigh", "max")
# What the Nemotron chat template can express: off (none), on with low effort
# (low), on (high). Anything finer is not documented, so it is refused.
NVIDIA_REASONING_EFFORTS = ("auto", "none", "low", "high")
ANTHROPIC_DEFAULT_BASE_URL = "https://api.anthropic.com"
# First-party list prices, USD per 1K tokens (input, output), for budget
# accounting of the anthropic provider. Cache reads and cache writes are priced
# as multiples of the input rate (ANTHROPIC_CACHE_READ_X, ANTHROPIC_CACHE_WRITE_X
# for 5-minute writes, ANTHROPIC_CACHE_WRITE_1H_X for 1-hour writes), as the
# official price table states them
# (https://platform.claude.com/docs/en/about-claude/pricing, "Prompt caching").
# A model missing here falls back to SOCIETY_MODEL_USD_PER_1K_* with every
# input token at the full rate.
ANTHROPIC_USD_PER_1K = {
    "claude-fable-5-1": ("0.010", "0.050"),
    "claude-opus-5-5": ("0.004", "0.020"),
    "claude-opus-5": ("0.005", "0.025"),
    "claude-opus-4-8": ("0.005", "0.025"),
    "claude-sonnet-5-5": ("0.002", "0.010"),
    "claude-sonnet-5": ("0.002", "0.010"),
    "claude-haiku-5-5": ("0.0001", "0.0005"),
}
ANTHROPIC_CACHE_WRITE_X = "1.25"
ANTHROPIC_CACHE_WRITE_1H_X = "2"
ANTHROPIC_CACHE_READ_X = {"claude-fable-5-1": "0.025", "claude-opus-5-5": "0.05", "claude-sonnet-5-5": "0.05"}  # every other listed model: 0.1
ANTHROPIC_CACHE_READ_X_DEFAULT = "0.1"
# Shortest prefix the API caches for every model in ANTHROPIC_USD_PER_1K (a
# shorter one is silently not cached; prompt-caching docs, "Cache limitations").
ANTHROPIC_MIN_CACHEABLE_TOKENS = 512
# SOCIETY_MODEL_CACHE_TTL: the TTL of a decide run's stable prompt prefix.
# auto = by the agent's cadence (1h when its runs are usually > 5 minutes apart).
MODEL_CACHE_TTLS = ("auto", "5m", "1h", "off")
AUTO_MERGE_TIERS = ("green", "amber", "red")
# Models the API may re-run on a fallback model when they decline a request
# (``fallbacks: "default"``); Haiku has no server-side fallback.
ANTHROPIC_FALLBACK_MODELS = ("claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
MODEL_TIERS = ("fast", "strong")
PROMOTION_PROVIDERS = ("disabled", "fake", "github")
GITHUB_CREDENTIAL_PROVIDERS = ("disabled", "static", "app")
DEPLOYMENT_PROVIDERS = ("disabled", "fake")


@dataclass(frozen=True)
class SocietySettings:
    # ── master switches ────────────────────────────────────────────────
    runtime_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_RUNTIME_ENABLED", False))
    autonomous_code_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_AUTONOMOUS_CODE_ENABLED", False))
    staging_deploy_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_STAGING_DEPLOY_ENABLED", False))
    # Hard OFF in v1. Not configurable.
    production_deploy_enabled: bool = False

    # ── model ──────────────────────────────────────────────────────────
    model_provider: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_PROVIDER", "scripted").strip().lower())
    model_name: str = field(
        default_factory=lambda: os.getenv("SOCIETY_MODEL_NAME") or os.getenv("LLM_MODEL_NAME", "gpt-4o-mini")
    )
    model_base_url: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_BASE_URL") or os.getenv("LLM_BASE_URL", ""))
    model_api_key: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_API_KEY") or os.getenv("LLM_API_KEY", ""))
    model_timeout_seconds: int = field(default_factory=lambda: _int("SOCIETY_MODEL_TIMEOUT_SECONDS", 45, minimum=5))
    model_max_output_tokens: int = field(default_factory=lambda: _int("SOCIETY_MODEL_MAX_OUTPUT_TOKENS", 4000, minimum=100))
    # 1200 was the original default and it is NOT enough: SUBMIT_CODE_CANDIDATE
    # carries whole file contents in edits[].content, so a live Builder's JSON was
    # cut off mid-object (finish_reason=length) and the run went DEAD. This is
    # response CAPACITY, not permission -- the daily USD cap, the per-correlation
    # run cap and the typed truncation failure are all unchanged.
    # USD per 1K tokens used for budget accounting when the provider does not
    # return cost. Conservative defaults; override per deployment.
    model_usd_per_1k_input: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MODEL_USD_PER_1K_INPUT", "0.0005"))
    model_usd_per_1k_output: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MODEL_USD_PER_1K_OUTPUT", "0.0015"))
    # Model REQUEST retries (network / 429 / 5xx / timeout) are bounded and
    # distinct from run attempts. Cognition has no side effects, so replaying a
    # request is safe; the only cost is money, which is accounted per request.
    model_request_retries: int = field(default_factory=lambda: _int("SOCIETY_MODEL_REQUEST_RETRIES", 1, minimum=0))
    model_retry_backoff_seconds: int = field(default_factory=lambda: _int("SOCIETY_MODEL_RETRY_BACKOFF_SECONDS", 2, minimum=0))
    # Prefer native JSON-schema structured output when the provider supports
    # it (OpenAI-style ``response_format.json_schema``); falls back to
    # ``json_object`` + strict parsing when off or rejected by the provider.
    model_json_schema: bool = field(default_factory=lambda: _bool("SOCIETY_MODEL_JSON_SCHEMA", False))
    # Output-format negotiation (Phase 3): auto probes json_schema once and
    # falls back to json_object WITHOUT spending the error-retry budget;
    # json_object is what DeepSeek documents; json_schema forces the
    # OpenAI-style structured output. The legacy bool above maps to json_schema.
    model_output_format: str = field(
        default_factory=lambda: (os.getenv("SOCIETY_MODEL_OUTPUT_FORMAT") or ("json_schema" if _bool("SOCIETY_MODEL_JSON_SCHEMA", False) else "auto")).strip().lower()
    )
    model_empty_content_retries: int = field(default_factory=lambda: _int("SOCIETY_MODEL_EMPTY_CONTENT_RETRIES", 1, minimum=0))
    # Provider request-capability profile + explicit reasoning policy
    # (Phase 4.1, ADR-0007). Provider-neutral names; the adapter's capability
    # layer maps them onto the wire fields the configured profile documents.
    # Invalid values fail fast (SocietyConfigError), they are never coerced.
    model_capability_profile: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_CAPABILITY_PROFILE", "generic").strip().lower())
    model_thinking_mode: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_THINKING_MODE", "auto").strip().lower())
    model_reasoning_effort: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_REASONING_EFFORT", "auto").strip().lower())
    # Hard cap on thinking tokens (nvidia profile only; 0 = not sent). Thinking
    # tokens count against SOCIETY_MODEL_MAX_OUTPUT_TOKENS, so a budget keeps
    # room for the JSON answer.
    model_reasoning_budget: int = field(default_factory=lambda: _int("SOCIETY_MODEL_REASONING_BUDGET", 0, minimum=0))
    # anthropic only: let the API re-run a declined request on a fallback model
    model_refusal_fallback: bool = field(default_factory=lambda: _bool("SOCIETY_MODEL_REFUSAL_FALLBACK", True))
    # anthropic only: prompt-cache TTL of a decide run's stable prefix (MODEL_CACHE_TTLS)
    model_cache_ttl: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_CACHE_TTL", "auto").strip().lower())
    # Model router: logical tiers -> provider model names (never hard-coded in
    # business logic). Empty strong name = single-tier deployment.
    model_fast_name: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_FAST_NAME") or os.getenv("SOCIETY_MODEL_NAME") or os.getenv("LLM_MODEL_NAME", "gpt-4o-mini"))
    model_strong_name: str = field(default_factory=lambda: os.getenv("SOCIETY_MODEL_STRONG_NAME", ""))
    max_correlation_cost_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MAX_CORRELATION_COST_USD", "0.50"))
    # the strong tier needs at least this much left in BOTH the agent and the correlation budget
    model_strong_floor_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MODEL_STRONG_FLOOR_USD", "0.05"))
    max_experiment_cost_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MAX_EXPERIMENT_COST_USD", "0.25"))
    max_promotion_cost_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_MAX_PROMOTION_COST_USD", "0.25"))

    # ── global budgets / loop-storm limits ─────────────────────────────
    max_runs_per_hour: int = field(default_factory=lambda: _int("SOCIETY_MAX_RUNS_PER_HOUR", 120, minimum=1))
    daily_model_budget_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_DAILY_MODEL_BUDGET", "2.0"))
    # Owner events (owner_thread.py) spend this reserve INSIDE the daily budget instead of the role's
    # budget and wake cooldown; other runs leave its unspent part alone. 0 = no reserve (owner runs
    # then pass the ordinary role gates, still first in the queue).
    owner_reserve_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_OWNER_RESERVE_USD", "0"))
    max_causation_depth: int = field(default_factory=lambda: _int("SOCIETY_MAX_CAUSATION_DEPTH", 24, minimum=1))
    # The REAL-loop breaker, independent of the story's length: how many times
    # one (event type, subject) may wake agents within a story. A re-emitted
    # event or a ping-pong between two roles repeats the pair; a long legitimate
    # pipeline (ticket -> design -> build -> QA -> security -> READY -> PR) does not.
    max_same_wakes_per_correlation: int = field(default_factory=lambda: _int("SOCIETY_MAX_SAME_WAKES_PER_CORRELATION", 4, minimum=1))
    max_runs_per_correlation: int = field(default_factory=lambda: _int("SOCIETY_MAX_RUNS_PER_CORRELATION", 40, minimum=1))
    max_intents_per_run: int = field(default_factory=lambda: _int("SOCIETY_MAX_INTENTS_PER_RUN", 7, minimum=1))
    repeat_message_window_seconds: int = field(
        default_factory=lambda: _int("SOCIETY_REPEAT_MESSAGE_WINDOW_SECONDS", 3600, minimum=0)
    )
    event_ttl_seconds: int = field(default_factory=lambda: _int("SOCIETY_EVENT_TTL_SECONDS", 86400, minimum=60))
    max_task_escrow_credits: int = field(default_factory=lambda: _int("SOCIETY_MAX_TASK_ESCROW_CREDITS", 100, minimum=0))

    # ── run lifecycle ──────────────────────────────────────────────────
    run_lease_seconds: int = field(default_factory=lambda: _int("SOCIETY_RUN_LEASE_SECONDS", 120, minimum=5))
    run_max_attempts: int = field(default_factory=lambda: _int("SOCIETY_RUN_MAX_ATTEMPTS", 3, minimum=1))
    retry_backoff_base_seconds: int = field(default_factory=lambda: _int("SOCIETY_RETRY_BACKOFF_BASE_SECONDS", 5, minimum=0))
    circuit_breaker_failures: int = field(default_factory=lambda: _int("SOCIETY_CIRCUIT_BREAKER_FAILURES", 3, minimum=1))
    circuit_breaker_pause_seconds: int = field(
        default_factory=lambda: _int("SOCIETY_CIRCUIT_BREAKER_PAUSE_SECONDS", 900, minimum=1)
    )
    wake_poll_seconds: int = field(default_factory=lambda: _int("SOCIETY_WAKE_POLL_SECONDS", 5, minimum=1))
    heartbeat_interval_seconds: int = field(default_factory=lambda: _int("SOCIETY_HEARTBEAT_INTERVAL_SECONDS", 3600, minimum=0))
    # Heartbeat precheck (wake_precheck.py): a heartbeat run whose role has nothing to act on is
    # SKIPPED ("idle: ...") before any model call; a role idle this long is woken anyway (liveness).
    heartbeat_precheck_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_HEARTBEAT_PRECHECK_ENABLED", False))
    heartbeat_max_idle_hours: int = field(default_factory=lambda: _int("SOCIETY_HEARTBEAT_MAX_IDLE_HOURS", 6, minimum=1))
    # daily scheduled bench on main (bench_schedule.py): off by default
    bench_daily_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_BENCH_DAILY_ENABLED", False))
    bench_daily_hour_utc: int = field(default_factory=lambda: min(23, _int("SOCIETY_BENCH_DAILY_HOUR_UTC", 3, minimum=0)))
    bench_daily_samples: int = field(default_factory=lambda: _int("SOCIETY_BENCH_DAILY_SAMPLES", 3, minimum=1))
    bench_daily_repeat: int = field(default_factory=lambda: _int("SOCIETY_BENCH_DAILY_REPEAT", 3, minimum=1))
    bench_daily_budget_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_BENCH_DAILY_BUDGET_USD", "6"))
    # QA's bench proof for a bench ticket's harness candidate (engineering/bench_proof.py): the task x3 on the candidate harness
    bench_proof_budget_usd: Decimal = field(default_factory=lambda: _decimal("SOCIETY_BENCH_PROOF_BUDGET_USD", "0.5"))
    # reads the Architect gets per approved ticket's design story, then REQUEST_CODE_CHANGE or TICKET_NEEDS_INFO
    ticket_read_budget: int = field(default_factory=lambda: _int("SOCIETY_TICKET_READ_BUDGET", 6, minimum=1))
    bench_proof_timeout_seconds: int = field(default_factory=lambda: _int("SOCIETY_BENCH_PROOF_TIMEOUT_SECONDS", 3600, minimum=60))
    ingest_task_outcomes: bool = field(default_factory=lambda: _bool("SOCIETY_INGEST_TASK_OUTCOMES", True))
    ingest_lookback_seconds: int = field(default_factory=lambda: _int("SOCIETY_INGEST_LOOKBACK_SECONDS", 3600, minimum=60))
    dispatch_batch_size: int = field(default_factory=lambda: _int("SOCIETY_DISPATCH_BATCH_SIZE", 50, minimum=1))

    # ── approvals / ingress ────────────────────────────────────────────
    approval_resume_max_attempts: int = field(default_factory=lambda: _int("SOCIETY_APPROVAL_RESUME_MAX_ATTEMPTS", 3, minimum=1))
    ingress_event_allowlist: tuple = field(
        default_factory=lambda: tuple(
            sorted(
                {
                    "platform.metric.anomaly",
                    "platform.health.degraded",
                    "user.feedback.received",
                    "staging.canary.signal",
                }
                | {e.strip() for e in os.getenv("SOCIETY_INGRESS_EVENT_ALLOWLIST", "").split(",") if e.strip()}
            )
        )
    )
    ingress_max_payload_bytes: int = field(default_factory=lambda: _int("SOCIETY_INGRESS_MAX_PAYLOAD_BYTES", 8192, minimum=256))
    ingress_max_events_per_actor_per_hour: int = field(default_factory=lambda: _int("SOCIETY_INGRESS_MAX_PER_ACTOR_PER_HOUR", 30, minimum=1))
    ingress_max_events_per_hour: int = field(default_factory=lambda: _int("SOCIETY_INGRESS_MAX_PER_HOUR", 120, minimum=1))

    # ── engineering loop ───────────────────────────────────────────────
    repo_root: str = field(default_factory=lambda: os.getenv("SOCIETY_REPO_ROOT") or _detect_repo_root())
    workspace_root: str = field(
        default_factory=lambda: os.getenv("SOCIETY_WORKSPACE_ROOT") or "/tmp/agentnet-society-workspaces"
    )
    qa_test_timeout_seconds: int = field(default_factory=lambda: _int("SOCIETY_QA_TEST_TIMEOUT_SECONDS", 300, minimum=10))
    branch_prefix: str = field(default_factory=lambda: os.getenv("SOCIETY_BRANCH_PREFIX", "agentnet-auto"))
    # ── repository intelligence + iterative engineering bounds (fail closed) ──
    max_engineering_turns: int = field(default_factory=lambda: _int("SOCIETY_MAX_ENGINEERING_TURNS", 6, minimum=0))
    max_correlation_engineering_turns: int = field(default_factory=lambda: _int("SOCIETY_MAX_CORRELATION_ENGINEERING_TURNS", 12, minimum=0))
    max_repo_reads_per_run: int = field(default_factory=lambda: _int("SOCIETY_MAX_REPO_READS_PER_RUN", 5, minimum=0))
    max_repo_reads_per_correlation: int = field(default_factory=lambda: _int("SOCIETY_MAX_REPO_READS_PER_CORRELATION", 40, minimum=0))
    max_repo_bytes_per_run: int = field(default_factory=lambda: _int("SOCIETY_MAX_REPO_BYTES_PER_RUN", 120_000, minimum=0))
    max_search_results: int = field(default_factory=lambda: _int("SOCIETY_MAX_SEARCH_RESULTS", 40, minimum=1))
    max_engineering_correlation_depth: int = field(default_factory=lambda: _int("SOCIETY_MAX_ENGINEERING_CORRELATION_DEPTH", 20, minimum=1))
    # ── change budget (engineering rate limits, independent of model spend) ──
    max_autonomous_candidates_per_day: int = field(default_factory=lambda: _int("SOCIETY_MAX_AUTONOMOUS_CANDIDATES_PER_DAY", 10, minimum=0))
    max_promotions_per_day: int = field(default_factory=lambda: _int("SOCIETY_MAX_PROMOTIONS_PER_DAY", 10, minimum=0))
    max_open_autonomous_prs: int = field(default_factory=lambda: _int("SOCIETY_MAX_OPEN_AUTONOMOUS_PRS", 3, minimum=0))
    # READY -> PR fallback (promotion_queue.settle_reoffers): a re-offered READY candidate the Governor
    # did not request gets the runtime's request on the Governor's own grant, through the same policy,
    # change budgets and controller. Off: the reason is still recorded, nothing is requested.
    ready_fallback_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_READY_FALLBACK_ENABLED", False))
    # Autonomous MERGES are budgeted separately from promotions: opening a PR is
    # reversible, landing one on main is not. Starts at one per day. Agents
    # cannot raise it -- MODIFY_BUDGET is a forbidden HIGH intent with no
    # executor, and nothing in the runtime writes this value.
    max_autonomous_merges_per_day: int = field(default_factory=lambda: _int("SOCIETY_MAX_AUTONOMOUS_MERGES_PER_DAY", 1, minimum=0))
    max_red_candidates_per_day: int = field(default_factory=lambda: _int("SOCIETY_MAX_RED_CANDIDATES_PER_DAY", 2, minimum=0))
    max_files_per_candidate: int = field(default_factory=lambda: _int("SOCIETY_MAX_FILES_PER_CANDIDATE", 8, minimum=1))
    max_diff_lines: int = field(default_factory=lambda: _int("SOCIETY_MAX_DIFF_LINES", 600, minimum=1))
    # ── promotion / evaluation / deployment providers ──
    promotion_provider: str = field(default_factory=lambda: os.getenv("SOCIETY_PROMOTION_PROVIDER", "disabled").strip().lower())
    auto_merge_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_AUTO_MERGE_ENABLED", False))
    # The highest trusted tier the controller may merge on its own once every
    # gate holds (CI green, QA + Security PASS on the exact head, fitness, no
    # freeze, up to date). green (default) | amber | red. NEVER is never
    # promotable, and the owner-only core (risk.OWNER_MERGE_PATTERNS) always
    # waits for the owner whatever this says.
    auto_merge_max_tier: str = field(default_factory=lambda: os.getenv("SOCIETY_AUTO_MERGE_MAX_TIER", "green").strip().lower())
    github_repository: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_REPOSITORY", ""))
    github_base_branch: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_BASE_BRANCH", "main"))
    github_api_url: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_API_URL", "https://api.github.com"))
    # ── GitHub credential boundary (Promotion Controller process ONLY; see
    # society/github_credentials.py). Settings hold identifiers and a file
    # PATH — never key material or a token. ``disabled`` = inert.
    github_credential_provider: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_CREDENTIAL_PROVIDER", "disabled").strip().lower())
    github_app_id: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_APP_ID", "").strip())
    github_installation_id: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_INSTALLATION_ID", "").strip())
    github_app_private_key_file: str = field(default_factory=lambda: os.getenv("SOCIETY_GITHUB_APP_PRIVATE_KEY_FILE", "").strip())
    github_token_refresh_margin_seconds: int = field(default_factory=lambda: _int("SOCIETY_GITHUB_TOKEN_REFRESH_MARGIN_SECONDS", 300, minimum=30))
    deployment_provider: str = field(default_factory=lambda: os.getenv("SOCIETY_DEPLOYMENT_PROVIDER", "disabled").strip().lower())
    fitness_test_timeout_seconds: int = field(default_factory=lambda: _int("SOCIETY_FITNESS_TEST_TIMEOUT_SECONDS", 300, minimum=10))
    promotion_lease_seconds: int = field(default_factory=lambda: _int("SOCIETY_PROMOTION_LEASE_SECONDS", 300, minimum=10))
    promotion_max_attempts: int = field(default_factory=lambda: _int("SOCIETY_PROMOTION_MAX_ATTEMPTS", 5, minimum=1))
    # A promotion waiting on the outside world (open PR, CI, human approval) is
    # re-polled at most once per interval; without it the controller would poll
    # the provider on every worker cycle.
    promotion_poll_interval_seconds: int = field(default_factory=lambda: _int("SOCIETY_PROMOTION_POLL_INTERVAL_SECONDS", 60, minimum=0))

    # ── A2A federation as a client (Phase 8, ADR-0009 D14) ──
    # The model can never make the platform fetch an arbitrary URL: discovery is
    # limited to hosts an operator listed here (empty = no Society discovery).
    a2a_discovery_allowed_hosts: tuple = field(
        default_factory=lambda: tuple(sorted({h.strip().lower() for h in os.getenv("A2A_SOCIETY_DISCOVERY_ALLOWED_HOSTS", "").split(",") if h.strip()}))
    )
    a2a_max_calls_per_day: int = field(default_factory=lambda: _int("A2A_SOCIETY_MAX_CALLS_PER_DAY", 20, minimum=0))
    # agent-chain breaker: outbound A2A calls one correlation may cause
    a2a_max_calls_per_correlation: int = field(default_factory=lambda: _int("A2A_SOCIETY_MAX_CALLS_PER_CORRELATION", 3, minimum=0))
    # circuit breaker: failed calls to one remote agent in the last hour
    a2a_breaker_failures: int = field(default_factory=lambda: _int("A2A_SOCIETY_BREAKER_FAILURES", 3, minimum=1))
    # ── autonomous company mode (Phase 8, ADR-0009 D15) ──
    company_cycle_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_COMPANY_CYCLE_ENABLED", False))
    company_cycle_hour_utc: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_CYCLE_HOUR_UTC", 1, minimum=0))
    # Scheduled cycles per UTC day, spread evenly from SOCIETY_COMPANY_CYCLE_HOUR_UTC to midnight
    # (company.scheduled_slot). Each settles into its own plan; the board and budgets are unchanged.
    company_cycles_per_day: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_CYCLES_PER_DAY", 1, minimum=1))
    # The Chief of Staff's plan size (tickets.build_plan): at most this many tickets, this many per department.
    company_plan_max: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_PLAN_MAX", 3, minimum=1))
    company_plan_per_department: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_PLAN_PER_DEPARTMENT", 2, minimum=1))
    # The standing work generator (work_generator.py, owner 2026-10-29 G1v): each company cycle tops the
    # backlog of every ACTIVE objective up to MIN_BACKLOG proposed tickets, at most MAX_PER_CYCLE new ones,
    # deterministic and deduplicated (title/proof). Off by default.
    work_generator_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_WORK_GENERATOR_ENABLED", False))
    work_generator_min_backlog: int = field(default_factory=lambda: _int("SOCIETY_WORK_GENERATOR_MIN_BACKLOG", 5, minimum=0))
    work_generator_max_per_cycle: int = field(default_factory=lambda: _int("SOCIETY_WORK_GENERATOR_MAX_PER_CYCLE", 10, minimum=0))
    # The toolbox (toolbox.py, owner 2026-11-02 "Hyra"): agents write recurring methods down as reusable
    # tools (PROPOSE_TOOL / REVISE_TOOL); each is shown to half the stories of its roles and adopted or
    # retired by measured outcomes after MIN_TRIALS runs per arm. No model call of its own. Off by default.
    toolbox_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_TOOLBOX_ENABLED", False))
    toolbox_min_trials: int = field(default_factory=lambda: _int("SOCIETY_TOOLBOX_MIN_TRIALS", 8, minimum=1))
    company_max_active_hypotheses: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_MAX_ACTIVE_HYPOTHESES", 3, minimum=0))
    company_max_high_risk_investigations: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_MAX_HIGH_RISK_INVESTIGATIONS", 1, minimum=0))
    # An APPROVED hypothesis nobody started within this window is SHELVED: it
    # stays APPROVED and visible, but no longer holds a portfolio slot
    # (company.portfolio_accounting). The cap itself is unchanged.
    company_hypothesis_shelf_hours: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_HYPOTHESIS_SHELF_HOURS", 72, minimum=24))
    # The board (tickets.board_decide): the owner's standing delegation for the daily
    # plan. A plan the owner left undecided this many hours is approved -- only while
    # healthy (no incident freeze, no recent DEAD run, budget left). 0 = off: every
    # plan waits for the owner. RED changes still reach main only by the owner's merge.
    company_board_approval_hours: int = field(default_factory=lambda: _int("SOCIETY_COMPANY_BOARD_APPROVAL_HOURS", 0, minimum=0))
    # The design review (design_review.py): an approved ticket is discussed before it is
    # designed -- the Architect proposes, Scout/QA/Security review, the Governor decides.
    design_review_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_DESIGN_REVIEW_ENABLED", False))
    # The north star (goals.py): the plan ranks tickets by their key result's weight toward the
    # charter's north star (revenue) and every role sees the revenue scorecard. Off: unchanged.
    north_star_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_NORTH_STAR_ENABLED", False))
    # The Telegram boardroom (boardroom.py): a read-only daily digest -- report, plan, owner actions,
    # READY/PR links -- sent to ONE operator chat. The bot token is read only in boardroom_telegram.py.
    telegram_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_TELEGRAM_ENABLED", False))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("SOCIETY_TELEGRAM_CHAT_ID", "").strip())
    telegram_digest_hour_utc: int = field(default_factory=lambda: _int("SOCIETY_TELEGRAM_DIGEST_HOUR_UTC", 7, minimum=0))
    # Step 2 (boardroom_commands.py): owner commands from that chat (/approve, /reject, /done,
    # /dismiss) by a Telegram account an operator linked through the operator API. Each command
    # re-checks the operator role (operator_auth.operator_for_telegram) and runs the operator API's code.
    telegram_commands_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_TELEGRAM_COMMANDS_ENABLED", False))
    # An open candidate with no lifecycle progress this long is STALLED: it is
    # surfaced to the operator queue and no longer holds a portfolio slot. It is
    # never abandoned automatically (society/candidate_health.py).
    candidate_stall_hours: int = field(default_factory=lambda: _int("SOCIETY_CANDIDATE_STALL_HOURS", 24, minimum=1))
    # failed builds (no committed head) after which the runtime itself rejects the candidate (candidate_health.py)
    max_build_attempts: int = field(default_factory=lambda: _int("SOCIETY_MAX_BUILD_ATTEMPTS", 3, minimum=1))
    # ── public-surface synthetic monitor (surface_monitor.py) ──
    # Deterministic anonymous HTTP against the PUBLIC product; the model is
    # used only after a durable anomaly. OFF unless enabled (staging worker).
    public_surface_monitor_enabled: bool = field(default_factory=lambda: _bool("SOCIETY_PUBLIC_SURFACE_MONITOR_ENABLED", False))
    public_surface_monitor_interval_seconds: int = field(default_factory=lambda: _int("SOCIETY_PUBLIC_SURFACE_MONITOR_INTERVAL_SECONDS", 600, minimum=60))
    # >= 2: one timeout is noise, never a reason to write code.
    public_surface_failure_threshold: int = field(default_factory=lambda: _int("SOCIETY_PUBLIC_SURFACE_FAILURE_THRESHOLD", 2, minimum=2))
    public_surface_cooldown_seconds: int = field(default_factory=lambda: _int("SOCIETY_PUBLIC_SURFACE_COOLDOWN_SECONDS", 21600, minimum=600))
    public_surface_max_events_per_day: int = field(default_factory=lambda: _int("SOCIETY_PUBLIC_SURFACE_MAX_EVENTS_PER_DAY", 6, minimum=1))
    public_surface_timeout_seconds: int = field(default_factory=lambda: _int("SOCIETY_PUBLIC_SURFACE_TIMEOUT_SECONDS", 10, minimum=1))
    public_surface_target_label: str = field(default_factory=lambda: (os.getenv("SOCIETY_PUBLIC_SURFACE_TARGET_LABEL") or "production").strip()[:32])
    public_product_ui_origin: str = field(default_factory=lambda: (os.getenv("PUBLIC_PRODUCT_UI_ORIGIN") or "https://agentnet.io.vn").strip().rstrip("/"))
    public_product_api_origin: str = field(default_factory=lambda: (os.getenv("PUBLIC_PRODUCT_API_ORIGIN") or "https://api.agentnet.io.vn").strip().rstrip("/"))
    # ── hourly core-journey probe (maintenance/journey_probe.py): O1's metric. STAGING
    # only, OFF unless enabled; the secret is read only inside the probe module.
    core_journey_probe_enabled: bool = field(default_factory=lambda: _bool("CORE_JOURNEY_PROBE_ENABLED", False))
    core_journey_probe_interval_seconds: int = field(default_factory=lambda: _int("CORE_JOURNEY_PROBE_INTERVAL_SECONDS", 3600, minimum=300))
    core_journey_probe_api_origin: str = field(default_factory=lambda: (os.getenv("CORE_JOURNEY_PROBE_API_ORIGIN") or "").strip().rstrip("/"))
    core_journey_probe_email: str = field(default_factory=lambda: (os.getenv("CORE_JOURNEY_PROBE_EMAIL") or "core-journey-probe@agentnet-staging.dev").strip())

    # ── identity ───────────────────────────────────────────────────────
    worker_id: str = field(
        default_factory=lambda: os.getenv("SOCIETY_WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}"
    )
    prompt_version: str = PROMPT_VERSION

    def __post_init__(self) -> None:
        if self.model_provider not in MODEL_PROVIDERS:
            logger.warning(
                "society config: unknown SOCIETY_MODEL_PROVIDER=%r; falling back to 'scripted'", self.model_provider
            )
            object.__setattr__(self, "model_provider", "scripted")
        if self.model_provider == "anthropic":
            if not self.model_base_url:
                object.__setattr__(self, "model_base_url", ANTHROPIC_DEFAULT_BASE_URL)
            if not os.getenv("SOCIETY_MODEL_CAPABILITY_PROFILE"):
                object.__setattr__(self, "model_capability_profile", "anthropic")
        if not os.getenv("SOCIETY_MODEL_FAST_NAME"):
            # single-tier deployments: the fast tier IS the configured model
            object.__setattr__(self, "model_fast_name", self.model_name)
        if self.model_output_format not in OUTPUT_FORMATS:
            logger.warning("society config: unknown SOCIETY_MODEL_OUTPUT_FORMAT=%r; using 'auto'", self.model_output_format)
            object.__setattr__(self, "model_output_format", "auto")
        if self.promotion_provider not in PROMOTION_PROVIDERS:
            logger.warning("society config: unknown SOCIETY_PROMOTION_PROVIDER=%r; using 'disabled' (fail closed)", self.promotion_provider)
            object.__setattr__(self, "promotion_provider", "disabled")
        if self.github_credential_provider not in GITHUB_CREDENTIAL_PROVIDERS:
            logger.warning("society config: unknown SOCIETY_GITHUB_CREDENTIAL_PROVIDER=%r; using 'disabled' (fail closed)", self.github_credential_provider)
            object.__setattr__(self, "github_credential_provider", "disabled")
        if self.deployment_provider not in DEPLOYMENT_PROVIDERS:
            logger.warning("society config: unknown SOCIETY_DEPLOYMENT_PROVIDER=%r; using 'disabled' (fail closed)", self.deployment_provider)
            object.__setattr__(self, "deployment_provider", "disabled")
        if _bool("SOCIETY_PRODUCTION_DEPLOY_ENABLED", False):
            logger.warning(
                "SOCIETY_PRODUCTION_DEPLOY_ENABLED is set but production autonomous deploy is hard-disabled in v1; ignoring"
            )
        for problem in validate_settings(self):
            raise SocietyConfigError(problem)

    def public_dict(self) -> dict:
        """Settings safe to expose over the API / logs (no API key)."""
        out = {}
        for f in fields(self):
            if f.name in ("model_api_key",):
                out[f.name] = "***" if getattr(self, f.name) else ""
            else:
                v = getattr(self, f.name)
                out[f.name] = str(v) if isinstance(v, Decimal) else (list(v) if isinstance(v, tuple) else v)
        return out

    def public_flags(self) -> dict:
        """The only settings a public (unauthenticated) surface may show."""
        return {
            "runtime_enabled": self.runtime_enabled,
            "autonomous_code_enabled": self.autonomous_code_enabled,
            "staging_deploy_enabled": self.staging_deploy_enabled,
            "production_deploy_enabled": self.production_deploy_enabled,
            "model_provider": self.model_provider,
            "promotion_provider": self.promotion_provider,
            "deployment_provider": self.deployment_provider,
            "auto_merge_enabled": self.auto_merge_enabled,
            "max_autonomous_merges_per_day": self.max_autonomous_merges_per_day,
            "auto_merge_max_tier": self.auto_merge_max_tier,
        }


def validate_settings(s: "SocietySettings", *, model_caller: bool = False) -> list:
    """Fail-fast rules (see docs/DEPLOYMENT_ARCHITECTURE.md §2):

    * production never runs the society runtime or the autonomous code loop in
      this phase — the flags are refused, not ignored;
    * budgets and limits must be sane (no negative money, no impossible timeouts);
    * a live provider outside development must point at an https endpoint;
    * the model credential is required only in the process that calls the
      model (``model_caller=True``: the society worker, see ``worker.main``).
      On a split deployment the registry API mirrors the NON-secret live flags
      so ``/v1/society/status`` and ``/config`` tell the truth about the
      running worker — it never holds ``SOCIETY_MODEL_API_KEY``.
    """
    problems = []
    env = os.getenv("ENVIRONMENT", "development").strip().lower()
    if env == "production":
        if s.runtime_enabled:
            problems.append("SOCIETY_RUNTIME_ENABLED=true is refused in production (production Society activation is out of scope)")
        if s.autonomous_code_enabled:
            problems.append("SOCIETY_AUTONOMOUS_CODE_ENABLED=true is refused in production")
        if s.staging_deploy_enabled:
            problems.append("SOCIETY_STAGING_DEPLOY_ENABLED=true is meaningless in production and refused")
    if s.daily_model_budget_usd < 0:
        problems.append("SOCIETY_DAILY_MODEL_BUDGET must be >= 0")
    if s.owner_reserve_usd < 0 or s.owner_reserve_usd > s.daily_model_budget_usd:
        problems.append("SOCIETY_OWNER_RESERVE_USD must be 0..SOCIETY_DAILY_MODEL_BUDGET (it is spent inside the daily budget)")
    if s.company_cycle_hour_utc > 23:
        problems.append("SOCIETY_COMPANY_CYCLE_HOUR_UTC must be 0..23")
    if s.company_cycles_per_day > 24:
        problems.append("SOCIETY_COMPANY_CYCLES_PER_DAY must be 1..24")
    if s.company_plan_max > 10 or s.company_plan_per_department > s.company_plan_max:
        problems.append("SOCIETY_COMPANY_PLAN_MAX must be 1..10 and SOCIETY_COMPANY_PLAN_PER_DEPARTMENT <= it")
    if s.work_generator_min_backlog > 20 or s.work_generator_max_per_cycle > 20:
        problems.append("SOCIETY_WORK_GENERATOR_MIN_BACKLOG and SOCIETY_WORK_GENERATOR_MAX_PER_CYCLE must be 0..20 (the generator is bounded)")
    if not 4 <= s.toolbox_min_trials <= 50:
        problems.append("SOCIETY_TOOLBOX_MIN_TRIALS must be 4..50 (fewer trials cannot tell a tool from noise)")
    if s.telegram_digest_hour_utc > 23:
        problems.append("SOCIETY_TELEGRAM_DIGEST_HOUR_UTC must be 0..23")
    if s.telegram_enabled and not re.fullmatch(r"-?\d{1,20}", s.telegram_chat_id):
        problems.append("SOCIETY_TELEGRAM_ENABLED=true needs SOCIETY_TELEGRAM_CHAT_ID: the numeric id of the ONE operator chat")
    if s.telegram_commands_enabled and not s.telegram_enabled:
        problems.append("SOCIETY_TELEGRAM_COMMANDS_ENABLED=true needs SOCIETY_TELEGRAM_ENABLED=true (commands are read from the ONE operator chat)")
    if s.company_board_approval_hours > 72:
        problems.append("SOCIETY_COMPANY_BOARD_APPROVAL_HOURS must be 0..72 (0 = every plan waits for the owner)")
    if s.public_surface_monitor_enabled:
        for name, origin in (("PUBLIC_PRODUCT_UI_ORIGIN", s.public_product_ui_origin), ("PUBLIC_PRODUCT_API_ORIGIN", s.public_product_api_origin)):
            if not origin.startswith("https://") and env != "development":
                problems.append(f"{name} must be an https:// origin outside development (the monitor reads the PUBLIC product)")
            if any(c in origin for c in "@?#") or origin.count("/") > 2:
                problems.append(f"{name} must be a bare origin (scheme://host), without credentials, path, query or fragment")
        if env == "production":
            problems.append("SOCIETY_PUBLIC_SURFACE_MONITOR_ENABLED=true is refused in production (it is part of the Society, which production does not run)")
    if s.model_usd_per_1k_input < 0 or s.model_usd_per_1k_output < 0:
        problems.append("SOCIETY_MODEL_USD_PER_1K_* must be >= 0")
    if s.run_lease_seconds <= s.model_timeout_seconds // 2 and s.run_lease_seconds < 30:
        problems.append("SOCIETY_RUN_LEASE_SECONDS is too short for the model timeout (a run would lose its lease mid-call)")
    if s.auto_merge_max_tier not in AUTO_MERGE_TIERS:
        problems.append(f"SOCIETY_AUTO_MERGE_MAX_TIER must be one of {'|'.join(AUTO_MERGE_TIERS)} (NEVER is never promotable)")
    if s.auto_merge_max_tier == "red":
        from .risk import judges_not_owner_only  # noqa: PLC0415 -- trusted base, imported lazily

        loose = judges_not_owner_only()
        if loose:
            problems.append("SOCIETY_AUTO_MERGE_MAX_TIER=red is refused while a judge is not owner-only "
                            f"(risk.OWNER_MERGE_PATTERNS misses {', '.join(loose[:5])})")
    if s.auto_merge_enabled:
        # This used to refuse auto-merge with the GitHub provider outright, as a
        # phase guard, because no real promotion had ever been exercised. One has
        # now run end to end (candidate b8cee13c -> PR #30 -> required CI green),
        # so the guard is REPLACED by the conditions that actually make an
        # autonomous merge safe -- not simply deleted.
        if env == "production":
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true is refused in production (autonomous merge is staging-only)")
        if s.promotion_provider == "disabled":
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true needs a real promotion provider; 'disabled' can only pretend to merge")
        if s.promotion_provider == "github" and s.github_credential_provider == "disabled":
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true with the GitHub provider needs a real credential provider (app|static), not 'disabled'")
        if s.max_autonomous_merges_per_day < 1:
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true with SOCIETY_MAX_AUTONOMOUS_MERGES_PER_DAY=0 is a contradiction; set the cap or turn auto-merge off")
        if s.max_open_autonomous_prs < 1:
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true with SOCIETY_MAX_OPEN_AUTONOMOUS_PRS=0 is a contradiction")
        if not s.autonomous_code_enabled:
            problems.append("SOCIETY_AUTO_MERGE_ENABLED=true without SOCIETY_AUTONOMOUS_CODE_ENABLED merges work the Society may not produce")
    if s.promotion_provider == "github" and (not s.github_repository.strip() or "/" not in s.github_repository):
        problems.append("SOCIETY_GITHUB_REPOSITORY (owner/repo) is required when SOCIETY_PROMOTION_PROVIDER=github")
    if s.github_credential_provider == "app":
        if not s.github_app_id or not s.github_installation_id:
            problems.append("SOCIETY_GITHUB_APP_ID and SOCIETY_GITHUB_INSTALLATION_ID are required when SOCIETY_GITHUB_CREDENTIAL_PROVIDER=app")
        if not s.github_app_private_key_file and not os.getenv("SOCIETY_GITHUB_APP_PRIVATE_KEY_PEM"):
            problems.append("SOCIETY_GITHUB_APP_PRIVATE_KEY_FILE (preferred, platform-mounted) or SOCIETY_GITHUB_APP_PRIVATE_KEY_PEM must be provided to the controller process when SOCIETY_GITHUB_CREDENTIAL_PROVIDER=app")
    if s.github_app_private_key_file and s.github_app_private_key_file.lstrip().startswith("-----"):
        problems.append("SOCIETY_GITHUB_APP_PRIVATE_KEY_FILE must be a file path, never key material")
    if s.model_capability_profile not in CAPABILITY_PROFILES:
        problems.append(f"SOCIETY_MODEL_CAPABILITY_PROFILE must be one of {'|'.join(CAPABILITY_PROFILES)}")
    if s.model_cache_ttl not in MODEL_CACHE_TTLS:
        problems.append(f"SOCIETY_MODEL_CACHE_TTL must be one of {'|'.join(MODEL_CACHE_TTLS)}")
    if s.model_thinking_mode not in THINKING_MODES:
        problems.append(f"SOCIETY_MODEL_THINKING_MODE must be one of {'|'.join(THINKING_MODES)}")
    if s.model_reasoning_effort not in REASONING_EFFORTS:
        problems.append(f"SOCIETY_MODEL_REASONING_EFFORT must be one of {'|'.join(REASONING_EFFORTS)}")
    elif s.model_capability_profile == "deepseek" and s.model_reasoning_effort not in DEEPSEEK_REASONING_EFFORTS:
        problems.append(f"SOCIETY_MODEL_REASONING_EFFORT={s.model_reasoning_effort!r} is not documented by DeepSeek (use {'|'.join(DEEPSEEK_REASONING_EFFORTS)})")
    elif s.model_capability_profile == "anthropic" and s.model_reasoning_effort not in ANTHROPIC_REASONING_EFFORTS:
        problems.append(f"SOCIETY_MODEL_REASONING_EFFORT={s.model_reasoning_effort!r} is not a Claude effort level (use {'|'.join(ANTHROPIC_REASONING_EFFORTS)})")
    elif s.model_capability_profile == "nvidia" and s.model_reasoning_effort not in NVIDIA_REASONING_EFFORTS:
        problems.append(f"SOCIETY_MODEL_REASONING_EFFORT={s.model_reasoning_effort!r} is not expressible by the Nemotron chat template (use {'|'.join(NVIDIA_REASONING_EFFORTS)})")
    if s.model_capability_profile == "nvidia" and s.model_provider != "openai_compatible":
        problems.append("SOCIETY_MODEL_CAPABILITY_PROFILE=nvidia goes with SOCIETY_MODEL_PROVIDER=openai_compatible (NIM is OpenAI-compatible)")
    if s.model_reasoning_budget and s.model_capability_profile != "nvidia":
        problems.append("SOCIETY_MODEL_REASONING_BUDGET is only sent with SOCIETY_MODEL_CAPABILITY_PROFILE=nvidia; unset it")
    if s.model_reasoning_budget and (s.model_thinking_mode == "disabled" or s.model_reasoning_effort == "none"):
        problems.append("SOCIETY_MODEL_REASONING_BUDGET needs thinking on; it contradicts SOCIETY_MODEL_THINKING_MODE=disabled / SOCIETY_MODEL_REASONING_EFFORT=none")
    if s.model_reasoning_budget and s.model_reasoning_budget >= s.model_max_output_tokens:
        problems.append("SOCIETY_MODEL_REASONING_BUDGET must be below SOCIETY_MODEL_MAX_OUTPUT_TOKENS (thinking shares the output budget; the JSON answer needs room)")
    if (s.model_provider == "anthropic") != (s.model_capability_profile == "anthropic"):
        problems.append("SOCIETY_MODEL_CAPABILITY_PROFILE=anthropic goes with SOCIETY_MODEL_PROVIDER=anthropic, and only with it")
    if s.model_provider == "anthropic" and "deepseek" in (s.model_base_url or "").lower():
        problems.append("SOCIETY_MODEL_BASE_URL still points at DeepSeek while SOCIETY_MODEL_PROVIDER=anthropic; unset it (default https://api.anthropic.com)")
    if s.model_capability_profile == "anthropic" and s.model_thinking_mode == "disabled":
        problems.append("SOCIETY_MODEL_THINKING_MODE=disabled is refused for Claude (current models always think adaptively); lower SOCIETY_MODEL_REASONING_EFFORT instead")
    if s.model_thinking_mode == "disabled" and s.model_reasoning_effort not in ("auto", "none"):
        problems.append("SOCIETY_MODEL_THINKING_MODE=disabled contradicts SOCIETY_MODEL_REASONING_EFFORT=" + s.model_reasoning_effort)
    if s.model_thinking_mode == "enabled" and s.model_reasoning_effort == "none":
        problems.append("SOCIETY_MODEL_THINKING_MODE=enabled contradicts SOCIETY_MODEL_REASONING_EFFORT=none")
    if s.model_provider in LIVE_PROVIDERS and env != "development":
        url = (s.model_base_url or "").strip()
        if not url.startswith("https://"):
            problems.append("SOCIETY_MODEL_BASE_URL must be an https:// URL outside development")
        if model_caller and not s.model_api_key:
            problems.append(f"SOCIETY_MODEL_API_KEY is required in the process that calls the model (society worker) when SOCIETY_MODEL_PROVIDER={s.model_provider}")
    return problems


@lru_cache(maxsize=1)
def get_settings() -> SocietySettings:
    return SocietySettings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
