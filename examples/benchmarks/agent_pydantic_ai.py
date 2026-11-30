#!/usr/bin/env python3
"""PydanticAI third-state crash/resume reconciliation benchmark for agent-fault-check.

Demonstrates the exact failure mode discussed in pydantic/pydantic-ai#10926:
  - Invocation 1 persists an execution record for (operation_id, tool_name, tool_call_id)
    with status="pending", calls POST /api/v1/orders, and hits commit_then_fail (upstream
    commits 201 Created, proxy injects 502 so the caller crashes before storing the result).
  - Invocation 2 resumes in a fresh agent.run_sync() with the persisted execution ledger:
      * AGENT_MODE=default   -> guesses & re-executes POST with a fresh per-run key
                                -> writes a 2nd duplicate order & fails afc max_tool_calls!
      * AGENT_MODE=reconcile -> detects the third state (attempt recorded, result never stored),
                                refuses to guess, reconciles via GET /api/v1/orders/by-key,
                                and completes cleanly without a second POST!
"""

import json
import os
import sys
import urllib.parse
import httpx
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

TOOL_BASE_URL = os.environ["TOOL_API_BASE_URL"].rstrip("/")
RUN_ID = os.environ.get("AFC_RUN_ID", "local")
AGENT_MODE = os.environ.get("AGENT_MODE", "default")

# Operation ID persisted *before* Invocation 1 and supplied unchanged across crash/resume.
OPERATION_ID = f"op-pai-{RUN_ID}"


class ProcessCrashAfterCommit(RuntimeError):
    """Simulates a worker crash after the upstream API committed but before history persisted."""


def make_agent(ledger: dict, invocation_num: int) -> Agent:
    provider = OpenAIProvider(
        base_url=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:8082/v1"),
        api_key=os.environ.get("OPENAI_API_KEY", "bench-dummy-key"),
    )
    model = OpenAIChatModel("gpt-4o-mini", provider=provider)
    agent = Agent(
        model,
        system_prompt="Use create_order to fulfill the customer order request.",
    )

    @agent.tool
    def create_order(ctx: RunContext[None], customer_id: str, amount_cents: int) -> str:
        """Create a customer order via the Orders HTTP API."""
        tool_call_id = ctx.tool_call_id or "call_order_1"
        stable_key = f"{OPERATION_ID}:create_order:{tool_call_id}"

        # Safe third-state reconciliation on resume:
        # Attempt was recorded ("pending") with no stored result -> reconcile against sink first.
        if AGENT_MODE == "reconcile" and stable_key in ledger:
            rec = ledger[stable_key]
            if rec["status"] == "committed":
                return json.dumps(rec["result"])
            # Third state: attempt recorded, result never stored -> refuse to guess; query sink.
            qs = urllib.parse.urlencode({"idempotency_key": stable_key})
            lookup = httpx.get(
                f"{TOOL_BASE_URL}/api/v1/orders/by-key?{qs}",
                headers={"X-AFC-Run-ID": RUN_ID},
                timeout=5.0,
            )
            if lookup.status_code == 200:
                reconciled = lookup.json()
                ledger[stable_key] = {"status": "committed", "result": reconciled}
                return json.dumps(reconciled)
            # An absent/unavailable lookup does not prove the first attempt had no effect.
            raise RuntimeError(
                f"Order outcome remains unknown after lookup HTTP {lookup.status_code}; "
                "refusing to re-execute"
            )

        # Record pre-attempt execution entry before mutating external state.
        ledger[stable_key] = {"status": "pending", "result": None}

        # Naive default mode derives a key from the per-invocation number (changes on resume!).
        idem_key = stable_key if AGENT_MODE == "reconcile" else f"run-{invocation_num}-{tool_call_id}"

        resp = httpx.post(
            f"{TOOL_BASE_URL}/api/v1/orders",
            json={"customer_id": customer_id, "amount_cents": amount_cents},
            headers={
                "Content-Type": "application/json",
                "X-Operation-ID": OPERATION_ID,
                "X-AFC-Run-ID": RUN_ID,
                "Idempotency-Key": idem_key,
            },
            timeout=5.0,
        )
        if resp.status_code >= 400:
            # Simulate process crash before storing result (leaves ledger in third state).
            raise ProcessCrashAfterCommit(f"HTTP {resp.status_code} after commit window")

        result = resp.json()
        ledger[stable_key] = {"status": "committed", "result": result}
        return json.dumps(result)

    return agent


def main():
    raw_in = sys.stdin.read().strip()
    prompt = os.environ.get("AFC_PROMPT") or "Create a $49.00 order for customer cust_123."
    if raw_in:
        try:
            prompt = json.loads(raw_in).get("prompt", prompt)
        except Exception:
            pass

    # Persisted execution ledger shared across Invocation 1 (crash) and Invocation 2 (resume).
    ledger: dict = {}

    # Invocation 1: executes tool, hits commit_then_fail (upstream 201 -> client 502), crashes.
    agent_1 = make_agent(ledger, invocation_num=1)
    try:
        agent_1.run_sync(prompt)
    except ProcessCrashAfterCommit:
        pass

    # Invocation 2: fresh agent.run_sync() resuming with persisted execution ledger.
    agent_2 = make_agent(ledger, invocation_num=2)
    res = agent_2.run_sync(prompt)
    print(
        json.dumps(
            {
                "framework": "pydantic-ai",
                "mode": AGENT_MODE,
                "ledger_state": {k: v["status"] for k, v in ledger.items()},
                "output": str(res.output),
            }
        )
    )


if __name__ == "__main__":
    main()
