#!/usr/bin/env python3
"""Run the 3-framework agent-fault-check crash-test benchmark end-to-end.

Starts the local Orders Tool API + deterministic OpenAI-compatible mock LLM,
runs `afc` against LangGraph, OpenAI Agents SDK, and CrewAI in both `default`
and `idempotent` modes, and prints a reproducible results summary.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON = os.environ.get("BENCH_PYTHON", sys.executable)
AFC_BIN = os.environ.get("AFC_BIN", "afc")
TOOL_PORT = int(os.environ.get("BENCH_TOOL_PORT", "8081"))
LLM_PORT = int(os.environ.get("BENCH_LLM_PORT", "8082"))

FRAMEWORKS = [
    ("LangGraph", "agent_langgraph.py"),
    ("OpenAI Agents SDK", "agent_openai_sdk.py"),
    ("CrewAI", "agent_crewai.py"),
]


def wait_http(url, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {url}")


def get_order_count():
    with urllib.request.urlopen(f"http://127.0.0.1:{TOOL_PORT}/internal/orders/count", timeout=3) as resp:
        return json.loads(resp.read().decode("utf-8"))["count"]


def reset_orders():
    req = urllib.request.Request(
        f"http://127.0.0.1:{TOOL_PORT}/internal/reset", method="POST", data=b"{}"
    )
    with urllib.request.urlopen(req, timeout=3):
        pass


def build_spec(agent_script, scenario_id):
    with open(os.path.join(DIR, "chaos-spec.yaml"), "r", encoding="utf-8") as f:
        text = f.read()
    # Replace python3 + script path for this framework
    text = text.replace(
        'argv: ["python3", "agent_langgraph.py"]',
        f'argv: ["{PYTHON}", "{agent_script}"]',
    )
    text = text.replace(
        '["python3", "tool_api.py"',
        f'["{PYTHON}", "tool_api.py"',
    )
    # Filter to a single scenario so we can inspect exact DB row count per scenario
    import yaml

    data = yaml.safe_load(text)
    data["scenarios"] = [s for s in data["scenarios"] if s["id"] == scenario_id]
    return yaml.safe_dump(data, sort_keys=False)


def main():
    db_file = tempfile.NamedTemporaryFile(prefix="afc_bench_", suffix=".db", delete=False)
    db_file.close()
    env = os.environ.copy()
    env.update(
        {
            "BENCH_DB_PATH": db_file.name,
            "BENCH_TOOL_PORT": str(TOOL_PORT),
            "BENCH_LLM_PORT": str(LLM_PORT),
            "OPENAI_API_KEY": env.get("OPENAI_API_KEY", "bench-dummy-key"),
            "OPENAI_BASE_URL": env.get("OPENAI_BASE_URL", f"http://127.0.0.1:{LLM_PORT}/v1"),
            "CREWAI_TELEMETRY_OPT_OUT": "true",
            "OTEL_SDK_DISABLED": "true",
        }
    )

    tool_proc = subprocess.Popen(
        [PYTHON, os.path.join(DIR, "tool_api.py"), "server"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    llm_proc = subprocess.Popen(
        [PYTHON, os.path.join(DIR, "mock_llm.py")],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    try:
        wait_http(f"http://127.0.0.1:{TOOL_PORT}/health")
        wait_http(f"http://127.0.0.1:{LLM_PORT}/health")

        results = []
        scenarios = ["commit-then-fail-502", "malformed-json-response", "fail-before-upstream-503"]

        for fw_name, script in FRAMEWORKS:
            for mode in ("default", "idempotent"):
                run_env = env.copy()
                run_env["AGENT_MODE"] = mode
                row = {"framework": fw_name, "mode": mode}

                for sc in scenarios:
                    reset_orders()
                    spec_yaml = build_spec(script, sc)
                    spec_path = os.path.join(DIR, f".tmp-{sc}.yaml")
                    with open(spec_path, "w", encoding="utf-8") as f:
                        f.write(spec_yaml)
                    try:
                        proc = subprocess.run(
                            [AFC_BIN, "run", "--spec", spec_path, "--verbose"],
                            cwd=DIR,
                            env=run_env,
                            capture_output=True,
                            text=True,
                            timeout=45,
                        )
                    finally:
                        if os.path.exists(spec_path):
                            os.remove(spec_path)

                    orders = get_order_count()
                    row[sc] = {
                        "exit_code": proc.returncode,
                        "orders_written": orders,
                        "stdout": proc.stdout.strip(),
                        "stderr": proc.stderr.strip(),
                    }
                    status = "DUPLICATE WRITE" if (sc == "commit-then-fail-502" and orders > 1) else (
                        "PASS" if (proc.returncode == 0 and orders == 1) else f"EXIT {proc.returncode}"
                    )
                    print(
                        f"[{fw_name:18s} | {mode:10s} | {sc:24s}] afc_exit={proc.returncode} orders_written={orders} -> {status}",
                        flush=True,
                    )
                results.append(row)

        out_json = os.path.join(DIR, "benchmark_results.json")
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        print(f"\nSaved detailed results to {out_json}")

    finally:
        tool_proc.terminate()
        llm_proc.terminate()
        if os.path.exists(db_file.name):
            os.remove(db_file.name)


if __name__ == "__main__":
    main()
