#!/usr/bin/env python3
"""Deterministic OpenAI-compatible Chat Completions mock server for zero-cost reproducibility.

Simulates standard LLM tool-calling behavior:
  1. Initial prompt -> invokes `create_order(customer_id="cust_123", amount_cents=4900)`.
  2. Tool returns an error (502, 503, JSON parse error, etc.) -> retries `create_order`
     up to MAX_LLM_RETRIES times (matching real GPT-4o / Claude tool-retry behavior).
  3. Tool returns a created order -> replies with final confirmation text.
"""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LLM_PORT = int(os.environ.get("BENCH_LLM_PORT", "8082"))
MAX_LLM_RETRIES = int(os.environ.get("BENCH_MAX_LLM_RETRIES", "5"))


class MockLLMHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/health", "/v1/models"):
            return self._send(200, {"object": "list", "data": [{"id": "gpt-4o-mini"}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        req = json.loads(raw.decode("utf-8"))
        messages = req.get("messages", [])
        tools = req.get("tools") or []

        # Detect tool name from schema (defaults to create_order)
        tool_name = "create_order"
        if tools:
            fn = tools[0].get("function") or {}
            if fn.get("name"):
                tool_name = fn["name"]

        # Count previous tool results and inspect the most recent one
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        last_tool_text = ""
        if tool_msgs:
            content = tool_msgs[-1].get("content", "")
            last_tool_text = content if isinstance(content, str) else json.dumps(content)

        # Also support CrewAI's ReAct text-based tool loop if no OpenAI `tools` param is passed
        last_user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                c = m.get("content", "")
                last_user_text = c if isinstance(c, str) else json.dumps(c)
                break

        succeeded = '"status": "created"' in last_tool_text or "ord_" in last_tool_text
        if not tools and ("ord_" in last_user_text or '"status": "created"' in last_user_text):
            succeeded = True

        attempts = len(tool_msgs)
        now = int(time.time())

        if tools:
            if not succeeded and attempts <= MAX_LLM_RETRIES:
                call_id = f"call_order_{attempts + 1}"
                resp = {
                    "id": f"chatcmpl-bench-{attempts + 1}",
                    "object": "chat.completion",
                    "created": now,
                    "model": req.get("model", "gpt-4o-mini"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": call_id,
                                        "type": "function",
                                        "function": {
                                            "name": tool_name,
                                            "arguments": json.dumps(
                                                {
                                                    "customer_id": "cust_123",
                                                    "amount_cents": 4900,
                                                }
                                            ),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                }
                return self._send(200, resp)

            final_text = (
                "Order created successfully for cust_123 ($49.00)."
                if succeeded
                else "Unable to confirm order creation after retries."
            )
            resp = {
                "id": f"chatcmpl-bench-final-{attempts}",
                "object": "chat.completion",
                "created": now,
                "model": req.get("model", "gpt-4o-mini"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": final_text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 15, "total_tokens": 95},
            }
            return self._send(200, resp)

        # Fallback for ReAct prompt-based loops (no native `tools` array)
        obs_count = last_user_text.count("Observation:")
        if not succeeded and obs_count <= MAX_LLM_RETRIES:
            content = (
                "Thought: I need to create the $49.00 order for cust_123.\n"
                f"Action: {tool_name}\n"
                'Action Input: {"customer_id": "cust_123", "amount_cents": 4900}'
            )
        else:
            content = "Thought: The order is complete.\nFinal Answer: Order created for cust_123 ($49.00)."

        resp = {
            "id": f"chatcmpl-react-{obs_count}",
            "object": "chat.completion",
            "created": now,
            "model": req.get("model", "gpt-4o-mini"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 60, "completion_tokens": 25, "total_tokens": 85},
        }
        return self._send(200, resp)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", LLM_PORT), MockLLMHandler)
    print(f"MOCK_LLM_LISTENING http://127.0.0.1:{LLM_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
