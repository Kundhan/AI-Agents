"""Runs the ops agent eval set with `adk eval` and builds the HTML report.

    python evals/run_evals.py                      # every case, 3 runs each
    python evals/run_evals.py --cases oom-root-cause,off-topic --runs 1

Runs locally against recorded incidents (OPS_MODE=local). The agent and the judge use Gemini
on Vertex AI through your Application Default Credentials; nothing else leaves the machine.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HISTORY = HERE / ".history"


def stop_tree(process: subprocess.Popen) -> None:
    """Stops the run and every process it started (`adk` launches child processes)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
    else:
        process.kill()
    process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the ops agent evals.")
    parser.add_argument("--cases", default="", help="comma-separated eval ids (default: all)")
    parser.add_argument("--runs", type=int, default=None, help="runs per case (default: config)")
    parser.add_argument("--parallelism", type=int, default=4)
    parser.add_argument(
        "--timeout-minutes",
        type=int,
        default=45,
        help="stop the run if it takes longer, e.g. after the machine slept (default: 45)",
    )
    args = parser.parse_args()

    env = {
        **os.environ,
        "OPS_MODE": "local",
        "GOOGLE_GENAI_USE_VERTEXAI": "TRUE",  # the judge model reads these
        "GOOGLE_CLOUD_PROJECT": os.environ.get("GOOGLE_CLOUD_PROJECT", "gcp-operations-agent"),
        "GOOGLE_CLOUD_LOCATION": os.environ.get("OPS_MODEL_LOCATION", "global"),
        "PYTHONIOENCODING": "utf-8",
    }
    evalset = str(HERE / "ops_agent.evalset.json") + (f":{args.cases}" if args.cases else "")
    before = set(HISTORY.rglob("*.evalset_result.json"))
    command = [
        str(Path(sys.executable).with_name("adk")),
        "eval",
        str(ROOT / "ops_agent"),
        evalset,
        "--config_file_path",
        str(HERE / "test_config.json"),
        "--parallelism",
        str(args.parallelism),
        "--eval_storage_uri",
        HISTORY.resolve().as_uri(),
    ]
    if args.runs:
        command += ["--num_runs", str(args.runs)]
    print("Running:", " ".join(command[1:4]), "...", flush=True)
    process = subprocess.Popen(command, cwd=ROOT, env=env)
    try:
        status = process.wait(timeout=args.timeout_minutes * 60)
    except subprocess.TimeoutExpired:
        stop_tree(process)
        print(
            f"Stopped after {args.timeout_minutes} minutes. A run usually stalls when the "
            "machine sleeps; keep it awake and run again.",
            file=sys.stderr,
        )
        return 124

    new = sorted(
        set(HISTORY.rglob("*.evalset_result.json")) - before, key=lambda p: p.stat().st_mtime
    )
    if not new:
        print("No result file was written; see the output above.", file=sys.stderr)
        return status or 1
    subprocess.run([sys.executable, str(HERE / "report.py"), str(new[-1])], check=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
