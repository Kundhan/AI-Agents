import importlib.util
import json
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent / "evals"
spec = importlib.util.spec_from_file_location("eval_report", EVALS / "report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

EVALSET = json.loads((EVALS / "ops_agent.evalset.json").read_text(encoding="utf-8"))
CONFIG = json.loads((EVALS / "test_config.json").read_text(encoding="utf-8"))


def metric(name, score, status=1, rubric_scores=None, tokens=None):
    details = {"rubric_scores": rubric_scores, "token_usage_details": tokens}
    return {"metric_name": name, "score": score, "eval_status": status, "details": details}


def run(passed, fr_score, rationale):
    rubrics = [{"rubric_id": "oom-root-cause-t1-1", "score": fr_score, "rationale": rationale}]
    per_invocation = [
        metric(report.FR, fr_score, 1 if passed else 2, rubrics),
        metric(report.HL, 1.0),
        metric(report.TOOLS, 4.0, 4),
        metric(report.TOKENS, 1100.0, 4, tokens={"input_tokens": 1000, "output_tokens": 100}),
        metric(report.DURATION, 12.0, 4),
    ]
    actual = {
        "user_content": {"parts": [{"text": "demo-api keeps throwing errors. What's going on?"}]},
        "final_response": {"parts": [{"text": "Memory limit exceeded <b>."}]},
        "intermediate_data": {
            "invocation_events": [
                {
                    "author": "monitor",
                    "content": {"parts": [{"function_call": {"name": "read_logs", "args": {}}}]},
                }
            ]
        },
    }
    return {
        "eval_id": "oom-root-cause",
        "final_eval_status": 1 if passed else 2,
        "overall_eval_metric_results": [
            metric(report.FR, fr_score, 1 if passed else 2),
            metric(report.TU, None, 3),
            metric(report.HL, 1.0),
        ],
        "eval_metric_result_per_invocation": [
            {"actual_invocation": actual, "eval_metric_results": per_invocation}
        ],
    }


RESULT = {
    "creation_timestamp": 1796011925,
    "eval_case_results": [run(True, 1.0, "names the limit"), run(False, 0.0, "missed it")],
}


def test_summary_counts_runs_and_scores():
    s = report.summarize(RESULT, EVALSET, CONFIG)
    case = s["cases"][0]
    assert (case["runs_passed"], case["runs"]) == (1, 2)
    assert s["cases_all_runs_passed"] == 0
    assert case["metrics"][report.FR] == {"mean": 0.5, "min": 0.0}
    assert case["metrics"][report.TU]["mean"] is None  # not scored is not zero
    assert [v["score"] for v in case["rubrics"][0]["runs"]] == [1.0, 0.0]
    assert case["sample_run"]["turns"][0]["tool_calls"] == ["monitor: read_logs()"]


def test_cost_estimate_uses_list_prices():
    s = report.summarize(RESULT, EVALSET, CONFIG)
    expected = (1000 * report.PRICE_INPUT_PER_M + 100 * report.PRICE_OUTPUT_PER_M) / 1e6
    assert abs(s["est_cost_per_question"] - expected) < 1e-12


def test_html_escapes_model_output_and_is_self_contained():
    page = report.render(report.summarize(RESULT, EVALSET, CONFIG))
    assert "Memory limit exceeded &lt;b&gt;." in page
    assert "<script" not in page
    assert "1/2" in page
