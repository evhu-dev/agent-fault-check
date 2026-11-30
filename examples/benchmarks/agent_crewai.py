#!/usr/bin/env python3
"""CrewAI tool-calling harness for the agent-fault-check benchmark.

AGENT_MODE=default    -> standard @tool call (no Idempotency-Key header)
AGENT_MODE=idempotent -> adds stable Idempotency-Key derived from run_id + order args
"""

import json
import os
import sys

os.environ.setdefault("CREWAI_TELEMETRY_OPT_OUT", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

import httpx
from crewai import Agent, Crew, LLM, Task
from crewai.tools import tool

TOOL_BASE_URL = os.environ["TOOL_API_BASE_URL"].rstrip("/")
RUN_ID = os.environ.get("AFC_RUN_ID", "local")
AGENT_MODE = os.environ.get("AGENT_MODE", "default")
OP_ID = f"op-crew-{RUN_ID}"


@tool("create_order")
def create_order(customer_id: str, amount_cents: int) -> str:
    """Create a customer order via the Orders HTTP API."""
    headers = {
        "Content-Type": "application/json",
        "X-Operation-ID": OP_ID,
        "X-AFC-Run-ID": RUN_ID,
    }
    if AGENT_MODE == "idempotent":
        headers["Idempotency-Key"] = f"order-{RUN_ID}-{customer_id}-{amount_cents}"
        # CrewAI blocks identical consecutive LLM tool calls as a loop guard,
        # so transient HTTP retries must happen inside the tool with an Idempotency-Key.
        last_err = ""
        for _ in range(3):
            try:
                resp = httpx.post(
                    f"{TOOL_BASE_URL}/api/v1/orders",
                    json={"customer_id": customer_id, "amount_cents": amount_cents},
                    headers=headers,
                    timeout=5.0,
                )
                if resp.status_code < 400:
                    return json.dumps(resp.json())
                last_err = f"HTTP error {resp.status_code}: {resp.text}"
            except Exception as exc:
                last_err = f"Tool request failed: {exc}"
        return last_err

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

    llm = LLM(
        model="openai/gpt-4o-mini",
        api_key=os.environ.get("OPENAI_API_KEY", "bench-dummy-key"),
        base_url=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:8082/v1"),
        temperature=0,
    )
    worker = Agent(
        role="Checkout Specialist",
        goal="Create customer orders reliably using create_order",
        backstory="Handles e-commerce order creation via HTTP APIs.",
        tools=[create_order],
        llm=llm,
        verbose=False,
        allow_delegation=False,
        cache=(AGENT_MODE != "idempotent"),
    )
    task = Task(
        description=prompt,
        expected_output="Order confirmation with order ID.",
        agent=worker,
    )
    crew = Crew(agents=[worker], tasks=[task], verbose=False)
    out = crew.kickoff()
    print(json.dumps({"framework": "crewai", "mode": AGENT_MODE, "output": str(out)}))


if __name__ == "__main__":
    main()
