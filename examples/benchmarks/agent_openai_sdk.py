#!/usr/bin/env python3
"""OpenAI Agents SDK tool-calling harness for the agent-fault-check benchmark.

AGENT_MODE=default    -> standard @function_tool call (no Idempotency-Key header)
AGENT_MODE=idempotent -> adds stable Idempotency-Key derived from run_id + order args
"""

import json
import os
import sys
import httpx
from openai import AsyncOpenAI
from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool, set_tracing_disabled

set_tracing_disabled(True)

TOOL_BASE_URL = os.environ["TOOL_API_BASE_URL"].rstrip("/")
RUN_ID = os.environ.get("AFC_RUN_ID", "local")
AGENT_MODE = os.environ.get("AGENT_MODE", "default")
OP_ID = f"op-oai-{RUN_ID}"


@function_tool
def create_order(customer_id: str, amount_cents: int) -> str:
    """Create a customer order via the Orders HTTP API."""
    headers = {
        "Content-Type": "application/json",
        "X-Operation-ID": OP_ID,
        "X-AFC-Run-ID": RUN_ID,
    }
    if AGENT_MODE == "idempotent":
        headers["Idempotency-Key"] = f"order-{RUN_ID}-{customer_id}-{amount_cents}"

    try:
        resp = httpx.post(
            f"{TOOL_BASE_URL}/api/v1/orders",
            json={"customer_id": customer_id, "amount_cents": amount_cents},
            headers=headers,
            timeout=5.0,
        )
        if resp.status_code >= 400:
            return f"HTTP error {resp.status_code}: {resp.text}"
        data = resp.json()
        return json.dumps(data)
    except Exception as exc:
        return f"Tool request failed: {exc}"


def main():
    raw_in = sys.stdin.read().strip()
    prompt = os.environ.get("AFC_PROMPT") or "Create a $49.00 order for customer cust_123."
    if raw_in:
        try:
            prompt = json.loads(raw_in).get("prompt", prompt)
        except Exception:
            pass

    client = AsyncOpenAI(
        api_key=os.environ.get("OPENAI_API_KEY", "bench-dummy-key"),
        base_url=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:8082/v1"),
    )
    model = OpenAIChatCompletionsModel(model="gpt-4o-mini", openai_client=client)
    agent = Agent(
        name="CheckoutAgent",
        instructions="Use create_order to fulfill customer order requests. Retry on transient errors.",
        model=model,
        tools=[create_order],
    )
    res = Runner.run_sync(agent, prompt)
    print(json.dumps({"framework": "openai-agents", "mode": AGENT_MODE, "output": str(res.final_output)}))


if __name__ == "__main__":
    main()
