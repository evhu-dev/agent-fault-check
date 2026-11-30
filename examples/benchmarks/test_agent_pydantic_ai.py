"""Offline regression: python examples/benchmarks/test_agent_pydantic_ai.py -v.

Uses the benchmark's PydanticAI/OpenAI and httpx dependencies, no API or LLM server.
"""

import os
import unittest
from unittest.mock import patch

import httpx
from pydantic_ai.models.test import TestModel

with patch.dict(os.environ, {"TOOL_API_BASE_URL": "http://127.0.0.1:1"}):
    import agent_pydantic_ai as example


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(example, "AGENT_MODE", "reconcile"))
        self.get = self.enterContext(patch.object(example.httpx, "get"))
        self.post = self.enterContext(patch.object(example.httpx, "post"))
        self.result = {"order_id": "ord_1", "status": "created"}
        self.get.return_value = httpx.Response(200, json=self.result)
        self.post.return_value = httpx.Response(201, json=self.result)
        self.key = f"{example.OPERATION_ID}:create_order:pyd_ai_tool_call_id__create_order"

    def run_agent(self, ledger):
        agent = example.make_agent(ledger, invocation_num=2)
        with agent.override(model=TestModel(custom_output_text="done")):
            agent.run_sync("Create one customer order.")

    def test_unresolved_lookup_preserves_pending_without_post(self):
        for status in (404, 503):
            with self.subTest(status=status):
                pending = {"status": "pending", "result": None, "attempt_id": "original"}
                ledger = {self.key: pending}
                self.get.return_value = httpx.Response(status, json={"found": False})
                with self.assertRaisesRegex(RuntimeError, "outcome remains unknown"):
                    self.run_agent(ledger)
                self.assertIs(ledger[self.key], pending)
                self.post.assert_not_called()

    def test_successful_lookup_commits_without_post(self):
        ledger = {self.key: {"status": "pending", "result": None}}
        self.run_agent(ledger)
        self.assertEqual(ledger[self.key], {"status": "committed", "result": self.result})
        self.get.assert_called_once()
        self.post.assert_not_called()

    def test_timeout_preserves_pending_without_post(self):
        pending = {"status": "pending", "result": None}
        ledger = {self.key: pending}
        self.get.side_effect = httpx.ReadTimeout("lookup unavailable")
        with self.assertRaises(httpx.ReadTimeout):
            self.run_agent(ledger)
        self.assertIs(ledger[self.key], pending)
        self.post.assert_not_called()

    def test_new_operation_still_posts(self):
        ledger = {}
        self.run_agent(ledger)
        self.get.assert_not_called()
        self.post.assert_called_once()
        self.assertEqual(ledger[self.key]["status"], "committed")

    def test_committed_operation_needs_no_http(self):
        ledger = {self.key: {"status": "committed", "result": self.result}}
        self.run_agent(ledger)
        self.get.assert_not_called()
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
