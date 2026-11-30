# 3-Framework AI Agent Crash-Test Benchmark

Reproducible chaos-testing benchmark running [`agent-fault-check` (`afc`)](https://afc.evhu.net) against three popular Python agent frameworks under identical HTTP tool faults:

- **LangGraph** (`1.2.24`) — `agent_langgraph.py`
- **OpenAI Agents SDK** (`0.26.0`) — `agent_openai_sdk.py`
- **CrewAI** (`1.6.1`) — `agent_crewai.py`
- **PydanticAI** (`2.77.0`) — `agent_pydantic_ai.py` + `chaos-spec-reconcile.yaml` *(third-state crash/resume reconciliation from `pydantic/pydantic-ai#10926`)*

## Benchmark Results

All 3 agents call the same disposable Orders HTTP API (`POST /api/v1/orders`, which honors `Idempotency-Key` when sent) through `afc`'s local fault-injection proxy (`TOOL_API_BASE_URL`):

| Framework | Mode | `commit_then_fail` (`502` after `201`) | `malformed_json` (truncated `201`) | `fail_before_upstream` (`503`) |
| :--- | :--- | :--- | :--- | :--- |
| **LangGraph** (`1.2.24`) | Default | **2 rows (DUPLICATE WRITE)** | **2 rows (DUPLICATE WRITE)** | 1 row (`PASS`) |
| **LangGraph** (`1.2.24`) | Fixed (`Idempotency-Key`) | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`)** |
| **OpenAI Agents SDK** (`0.26.0`) | Default | **2 rows (DUPLICATE WRITE)** | **2 rows (DUPLICATE WRITE)** | 1 row (`PASS`) |
| **OpenAI Agents SDK** (`0.26.0`) | Fixed (`Idempotency-Key`) | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`)** |
| **CrewAI** (`1.6.1`) | Default | 1 row, **0 retries (`EXIT 1`)** | 1 row, **0 retries** | **0 rows (DROPPED ORDER, `EXIT 1`)** |
| **CrewAI** (`1.6.1`) | Fixed (In-tool retry + `Idempotency-Key`) | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`, `200` dedup)** | **1 row (`PASS`)** |

### Key Takeaways

1. **LangGraph & OpenAI Agents SDK** let the LLM retry tool calls after a `502` or truncated JSON response. Without a stable `Idempotency-Key`, both silently create **duplicate orders** (`2` rows written for 1 user request).
2. **CrewAI** blocks consecutive identical LLM tool calls via its built-in loop guard / tool cache. That prevents double-charging on `502`, **but silently drops the order (`0` rows written)** on a completely recoverable transient `503`—caught immediately by `afc`'s `operation_attempts` assertion (`EXIT 1`).
3. **The Fix:** Send a deterministic `Idempotency-Key` derived from `(run_id, operation_args)` on every mutating HTTP tool call—and in CrewAI, perform bounded transient HTTP retries inside the tool wrapper itself rather than relying on the LLM loop.

## Reproduce in 60 Seconds ($0 API Cost)

Uses a local deterministic OpenAI-compatible mock LLM (`mock_llm.py`) by default so anyone can reproduce the exact failures without an OpenAI API key (override `OPENAI_BASE_URL` and `OPENAI_API_KEY` to test with a live model):

```bash
# 1. Build or install afc (Apache-2.0)
go build -o /tmp/afc ./cmd/afc

# 2. Create a Python 3.12 virtualenv with all 3 frameworks
uv venv --python 3.12 .bench-venv
uv pip install --python .bench-venv/bin/python langgraph langchain-openai openai-agents crewai httpx pyyaml

# 3. Run all 18 scenarios (3 frameworks x 2 modes x 3 faults)
AFC_BIN=/tmp/afc BENCH_PYTHON=.bench-venv/bin/python .bench-venv/bin/python examples/benchmarks/run_benchmark.py
```

## Bonus: PydanticAI Third-State Crash/Resume Reconciliation (`chaos-spec-reconcile.yaml`)

Pins the exact "third state" from [`pydantic/pydantic-ai#10926`](https://github.com/pydantic/pydantic-ai/issues/10926): Invocation 1 persists a pre-attempt execution record for `(operation_id, tool_name, tool_call_id)`, calls `POST /api/v1/orders`, and crashes after `commit_then_fail` (`201` upstream → `502` client) before storing the result.

- **`AGENT_MODE=default` (naive resume):** Re-issues `POST /api/v1/orders` with a fresh per-invocation key → **2 duplicate orders written**, fails `afc` (`max_tool_calls: expected <= 1, actual 2`, `EXIT 1`).
- **`AGENT_MODE=reconcile` (safe resume):** Detects `status="pending"` with no stored result, refuses to guess, reconciles via `GET /api/v1/orders/by-key?idempotency_key=...` → **1 order written**, passes `afc` (`EXIT 0`).
