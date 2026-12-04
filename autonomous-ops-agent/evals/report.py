"""Turns an `adk eval` result file into a summary (JSON) and a self-contained HTML report.

    python evals/report.py <result.evalset_result.json> [--out evals/report.html]

The summary keeps what the report shows: per case and per run, the status, each metric's
score, every rubric verdict with the judge's reasoning, the agent's answer and its tool calls.
"""

from __future__ import annotations

import argparse
import datetime
import html
import json
import statistics
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVALSET = HERE / "ops_agent.evalset.json"
CONFIG = HERE / "test_config.json"

FR = "rubric_based_final_response_quality_v1"
TU = "rubric_based_tool_use_quality_v1"
HL = "hallucinations_v1"
TOOLS = "tool_call_count_v1"
TOKENS = "token_usage_v1"
DURATION = "invocation_duration_v1"
PASSED = 1

QUALITY_METRICS = [
    (FR, "Answer quality", "A Gemini judge checks the answer against this case's rubrics."),
    (TU, "Tool use", "A Gemini judge checks the tools the agent chose and the order it used them."),
    (HL, "Grounding", "Share of the answer's claims supported by what the tools returned."),
]

# Gemini 3.8 Flash list price on Vertex AI (USD per 1M tokens) when this report was built.
# Judge calls are not included in the estimate.
PRICE_INPUT_PER_M = 0.75
PRICE_OUTPUT_PER_M = 3.75


def _text(content: dict | None) -> str:
    parts = (content or {}).get("parts") or []
    return "\n".join(p["text"] for p in parts if p.get("text") and not p.get("thought")).strip()


def _tool_calls(invocation: dict) -> list[str]:
    calls = []
    for event in (invocation.get("intermediate_data") or {}).get("invocation_events") or []:
        for part in (event.get("content") or {}).get("parts") or []:
            call = part.get("function_call")
            if call:
                args = call.get("args") or {}
                shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in args.items())
                calls.append(f"{event.get('author', '')}: {call['name']}({shown})")
    return calls


def _metrics(results: list[dict]) -> dict[str, dict]:
    return {m["metric_name"]: m for m in results or []}


def summarize(result: dict, evalset: dict, config: dict) -> dict:
    cases_meta = {c["eval_id"]: c for c in evalset["eval_cases"]}
    rubric_text = {
        r["rubric_id"]: {"text": r["rubric_content"]["text_property"], "type": r.get("type", "")}
        for c in evalset["eval_cases"]
        for inv in c["conversation"]
        for r in inv.get("rubrics") or []
    }

    runs_by_case: dict[str, list[dict]] = defaultdict(list)
    for case_result in result["eval_case_results"]:
        overall = _metrics(case_result.get("overall_eval_metric_results"))
        turns = []
        for per_inv in case_result.get("eval_metric_result_per_invocation") or []:
            actual = per_inv["actual_invocation"]
            metrics = _metrics(per_inv.get("eval_metric_results"))
            verdicts = {}
            for name in (FR, TU):
                details = (metrics.get(name) or {}).get("details") or {}
                for score in details.get("rubric_scores") or []:
                    verdicts[score["rubric_id"]] = {
                        "score": score.get("score"),
                        "rationale": score.get("rationale") or "",
                    }
            usage = ((metrics.get(TOKENS) or {}).get("details") or {}).get(
                "token_usage_details"
            ) or {}
            turns.append(
                {
                    "question": _text(actual.get("user_content")),
                    "answer": _text(actual.get("final_response")),
                    "tool_calls": _tool_calls(actual),
                    "verdicts": verdicts,
                    "input_tokens": usage.get("input_tokens"),
                    "output_tokens": usage.get("output_tokens"),
                    "seconds": (metrics.get(DURATION) or {}).get("score"),
                    "tool_call_count": (metrics.get(TOOLS) or {}).get("score"),
                }
            )
        runs_by_case[case_result["eval_id"]].append(
            {
                "passed": case_result.get("final_eval_status") == PASSED,
                "scores": {
                    name: {
                        "score": (overall.get(name) or {}).get("score"),
                        "passed": (overall.get(name) or {}).get("eval_status") == PASSED,
                        "evaluated": (overall.get(name) or {}).get("eval_status") in (1, 2),
                    }
                    for name, _, _ in QUALITY_METRICS
                },
                "turns": turns,
            }
        )

    def mean(values):
        values = [v for v in values if v is not None]
        return statistics.fmean(values) if values else None

    cases = []
    ordered = [c["eval_id"] for c in evalset["eval_cases"] if c["eval_id"] in runs_by_case]
    for case_id in ordered:
        runs = runs_by_case[case_id]
        meta = cases_meta[case_id]
        all_turns = [t for r in runs for t in r["turns"]]
        metric_summary = {}
        for name, _, _ in QUALITY_METRICS:
            scores = [r["scores"][name]["score"] for r in runs if r["scores"][name]["evaluated"]]
            metric_summary[name] = {
                "mean": mean(scores),
                "min": min(scores) if scores else None,
            }
        rubrics = []
        for inv in meta["conversation"]:
            for r in inv.get("rubrics") or []:
                per_run = []
                for run in runs:
                    found = next(
                        (
                            t["verdicts"][r["rubric_id"]]
                            for t in run["turns"]
                            if r["rubric_id"] in t["verdicts"]
                        ),
                        None,
                    )
                    per_run.append(found)
                rubrics.append(
                    {"id": r["rubric_id"], **rubric_text[r["rubric_id"]], "runs": per_run}
                )
        cases.append(
            {
                "id": case_id,
                "title": meta["session_input"]["state"].get("eval_title", case_id),
                "scenario": meta["session_input"]["state"].get("ops_scenario", ""),
                "questions": [_text(inv["user_content"]) for inv in meta["conversation"]],
                "runs_passed": sum(r["passed"] for r in runs),
                "runs": len(runs),
                "metrics": metric_summary,
                "rubrics": rubrics,
                "sample_run": runs[0],
                "avg_input_tokens": mean([t["input_tokens"] for t in all_turns]),
                "avg_output_tokens": mean([t["output_tokens"] for t in all_turns]),
                "avg_seconds": mean([t["seconds"] for t in all_turns]),
                "avg_tool_calls": mean([t["tool_call_count"] for t in all_turns]),
            }
        )

    all_turns = [t for runs in runs_by_case.values() for r in runs for t in r["turns"]]
    avg_in = mean([t["input_tokens"] for t in all_turns]) or 0
    avg_out = mean([t["output_tokens"] for t in all_turns]) or 0
    judge = config["criteria"][FR]["judge_model_options"]["judge_model"]
    return {
        "eval_set": evalset["eval_set_id"],
        "description": evalset.get("description", ""),
        "created": datetime.datetime.fromtimestamp(
            result.get("creation_timestamp", 0), datetime.UTC
        ).strftime("%Y-%m-%d %H:%M UTC"),
        "judge_model": judge,
        "thresholds": {
            name: config["criteria"][name]["threshold"] for name, _, _ in QUALITY_METRICS
        },
        "runs_per_case": max((c["runs"] for c in cases), default=0),
        "cases_total": len(cases),
        "cases_all_runs_passed": sum(c["runs_passed"] == c["runs"] for c in cases),
        "runs_passed": sum(c["runs_passed"] for c in cases),
        "runs_total": sum(c["runs"] for c in cases),
        "metric_means": {
            name: mean([c["metrics"][name]["mean"] for c in cases])
            for name, _, _ in QUALITY_METRICS
        },
        "avg_seconds": mean([t["seconds"] for t in all_turns]),
        "avg_tool_calls": mean([t["tool_call_count"] for t in all_turns]),
        "avg_input_tokens": avg_in,
        "avg_output_tokens": avg_out,
        "est_cost_per_question": (avg_in * PRICE_INPUT_PER_M + avg_out * PRICE_OUTPUT_PER_M) / 1e6,
        "cases": cases,
    }


# ── HTML ────────────────────────────────────────────────────────────────────

CSS = """
:root{--bg:#f6f7f9;--panel:#ffffff;--ink:#16202b;--muted:#5b6876;--line:#dde2e8;
--accent:#1f6f8b;--pass:#1d7a4c;--pass-bg:#e3f3ea;--fail:#b4372f;--fail-bg:#f9e4e2;
--warn:#9a6a00;--na:#8a95a1;--code:#eef1f4;
--sans:"IBM Plex Sans",system-ui,-apple-system,"Segoe UI",sans-serif;
--mono:"IBM Plex Mono",ui-monospace,"Cascadia Mono",Consolas,monospace}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#0f151b;--panel:#161e26;
--ink:#e4e9ee;--muted:#9aa7b4;--line:#2a3541;--accent:#5fb3cf;--pass:#5cc58f;--pass-bg:#16301f;
--fail:#f08a80;--fail-bg:#3a1c1a;--warn:#e0b44a;--na:#6f7c88;--code:#1d2731;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0f151b;--panel:#161e26;--ink:#e4e9ee;--muted:#9aa7b4;
--line:#2a3541;--accent:#5fb3cf;--pass:#5cc58f;--pass-bg:#16301f;--fail:#f08a80;
--fail-bg:#3a1c1a;--warn:#e0b44a;--na:#6f7c88;--code:#1d2731;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 var(--sans)}
.wrap{max-width:1080px;margin:0 auto;padding-block:40px 64px;
padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
header{display:grid;gap:6px;margin-bottom:28px}
.eyebrow{font:500 12px/1 var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--accent)}
h1{font-size:clamp(26px,4vw,34px);line-height:1.15;margin:0;font-weight:600;text-wrap:balance}
h2{font-size:19px;margin:40px 0 12px;font-weight:600}
.lede{color:var(--muted);max-width:68ch;margin:0}
.meta{display:flex;flex-wrap:wrap;gap:6px 18px;color:var(--muted);font:13px var(--mono);margin-top:6px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px;display:grid;gap:4px}
.kpi b{font:600 26px/1.1 var(--sans);font-variant-numeric:tabular-nums}
.kpi span{color:var(--muted);font-size:13px}
.table-wrap{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;min-width:720px}
th,td{padding:11px 14px;text-align:left;border-bottom:1px solid var(--line);vertical-align:middle}
th{font:500 12px var(--mono);letter-spacing:.04em;text-transform:uppercase;color:var(--muted);white-space:nowrap}
tr:last-child td{border-bottom:0}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.case-title{font-weight:600}
.case-id{font:12px var(--mono);color:var(--muted)}
.dots{display:inline-flex;gap:4px;vertical-align:middle}
.dot{width:12px;height:12px;border-radius:3px;background:var(--fail)}
.dot.ok{background:var(--pass)}
.score{display:grid;gap:4px;min-width:92px}
.bar{height:5px;border-radius:3px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;background:var(--pass)}
.bar i.low{background:var(--fail)}
.sub{color:var(--muted);font-size:12px}
.na{color:var(--na)}
.pill{display:inline-block;font:500 12px var(--mono);padding:2px 8px;border-radius:999px}
.pill.ok{background:var(--pass-bg);color:var(--pass)}
.pill.bad{background:var(--fail-bg);color:var(--fail)}
details.case{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin-bottom:10px}
details.case>summary{cursor:pointer;padding:14px 16px;display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;list-style:none}
details.case>summary::-webkit-details-marker{display:none}
details.case>summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:10px}
details.case[open]>summary{border-bottom:1px solid var(--line)}
.case-body{padding:16px;display:grid;gap:18px;min-width:0}
.q{font-style:italic;color:var(--ink);margin:0}
.rubrics{display:grid;gap:10px;margin:0;padding:0;list-style:none}
.rubric{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;align-items:start}
.rubric .why{grid-column:2;color:var(--muted);font-size:13px}
.kind{font:11px var(--mono);color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.answer{background:var(--code);border-radius:8px;padding:12px 14px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;max-height:420px;overflow:auto}
.trace{font:12.5px/1.6 var(--mono);background:var(--code);border-radius:8px;padding:10px 14px;margin:0;overflow-x:auto;white-space:pre}
.label{font:500 12px var(--mono);text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:6px}
.method{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.method div{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.method p{margin:4px 0 0;color:var(--muted);font-size:14px}
footer{margin-top:40px;color:var(--muted);font-size:13px}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _fmt(value, digits=2, suffix="") -> str:
    return "—" if value is None else f"{value:.{digits}f}{suffix}"


def _score_cell(metric: dict, threshold: float) -> str:
    if metric["mean"] is None:
        return '<td class="num na">not scored</td>'
    low = metric["mean"] < threshold
    return (
        f'<td><div class="score"><span class="num">{metric["mean"]:.2f}'
        f' <span class="sub">min {metric["min"]:.2f}</span></span>'
        f'<span class="bar"><i class="{"low" if low else ""}" '
        f'style="width:{max(0, min(1, metric["mean"])) * 100:.0f}%"></i></span></div></td>'
    )


def _verdict(v) -> str:
    if v is None:
        return '<span class="dot" style="background:var(--na)" title="not scored"></span>'
    ok = (v["score"] or 0) >= 0.5
    return f'<span class="dot {"ok" if ok else ""}" title="score {v["score"]}"></span>'


def render(summary: dict) -> str:
    th = summary["thresholds"]
    kpis = [
        (
            f"{summary['cases_all_runs_passed']}/{summary['cases_total']}",
            "cases passed on every run",
        ),
        (f"{summary['runs_passed']}/{summary['runs_total']}", "individual runs passed"),
        (_fmt(summary["metric_means"][FR]), "answer quality (rubrics, 0–1)"),
        (_fmt(summary["metric_means"][HL]), "grounding (0–1)"),
        (_fmt(summary["avg_seconds"], 0, " s"), "per question, average"),
        (f"${summary['est_cost_per_question']:.3f}", "model cost per question (est.)"),
    ]
    rows = []
    for c in summary["cases"]:
        dots = "".join(
            f'<span class="dot {"ok" if i < c["runs_passed"] else ""}"></span>'
            for i in range(c["runs"])
        )
        rows.append(
            f'<tr><td><div class="case-title">{_e(c["title"])}</div>'
            f'<div class="case-id">{_e(c["id"])} · incident: {_e(c["scenario"])}</div></td>'
            f'<td class="num"><span class="dots" aria-label="{c["runs_passed"]} of {c["runs"]} runs passed">{dots}</span>'
            f' {c["runs_passed"]}/{c["runs"]}</td>'
            + "".join(_score_cell(c["metrics"][name], th[name]) for name, _, _ in QUALITY_METRICS)
            + f'<td class="num">{_fmt(c["avg_tool_calls"], 1)}</td>'
            f'<td class="num">{_fmt(c["avg_seconds"], 0, " s")}</td></tr>'
        )

    details = []
    for c in summary["cases"]:
        ok = c["runs_passed"] == c["runs"]
        rubric_items = []
        for r in c["rubrics"]:
            dots = "".join(_verdict(v) for v in r["runs"])
            why = next((v["rationale"] for v in r["runs"] if v and v.get("rationale")), "")
            if all(v is None for v in r["runs"]):
                why = (
                    "Not scored. ADK 2.14 scores per-turn rubrics only on the last turn of a "
                    "conversation; this turn is checked indirectly by the last turn's rubrics."
                )
            rubric_items.append(
                f'<li class="rubric"><span class="dots">{dots}</span>'
                f'<span><span class="kind">{_e(r["type"].replace("_", " ").lower())}</span><br>'
                f'{_e(r["text"])}</span><span class="why">{_e(why if why.startswith("Not scored") else "Judge, run 1: " + why)}</span></li>'
            )
        sample = c["sample_run"]
        turns_html = []
        for t in sample["turns"]:
            trace = "\n".join(t["tool_calls"]) or "(no tool calls)"
            turns_html.append(
                f'<div><div class="label">Question</div><p class="q">{_e(t["question"])}</p></div>'
                f'<div><div class="label">Tool calls, run 1</div><pre class="trace">{_e(trace)}</pre></div>'
                f'<div><div class="label">Answer, run 1</div><div class="answer">{_e(t["answer"])}</div></div>'
            )
        details.append(
            f'<details class="case"><summary><span class="pill {"ok" if ok else "bad"}">'
            f'{"PASS" if ok else "CHECK"} {c["runs_passed"]}/{c["runs"]}</span>'
            f'<span class="case-title">{_e(c["title"])}</span>'
            f'<span class="case-id">{_e(c["id"])}</span></summary>'
            f'<div class="case-body"><div><div class="label">Rubrics (one square per run)</div>'
            f'<ul class="rubrics">{"".join(rubric_items)}</ul></div>{"".join(turns_html)}</div></details>'
        )

    method = "".join(
        f'<div><b>{_e(label)}</b> <span class="sub">pass at ≥ {th[name]}</span><p>{_e(text)}</p></div>'
        for name, label, text in QUALITY_METRICS
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Ops Agent Eval Report</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&display=swap">
<style>{CSS}</style></head>
<body><div class="wrap">
<header><span class="eyebrow">autonomous-ops-agent · evaluation</span>
<h1>Does the ops agent find the real cause?</h1>
<p class="lede">Each case starts from a recorded incident, asks about the symptom a person would
notice, and checks the answer against rubrics for that incident. Every case runs
{summary['runs_per_case']} times, because model answers vary from run to run.</p>
<div class="meta"><span>{_e(summary['created'])}</span><span>eval set: {_e(summary['eval_set'])}</span>
<span>judge: {_e(summary['judge_model'])}</span><span>{summary['cases_total']} cases × {summary['runs_per_case']} runs</span></div>
</header>
<section class="kpis">{"".join(f'<div class="kpi"><b>{_e(v)}</b><span>{_e(k)}</span></div>' for v, k in kpis)}</section>
<h2>Results by case</h2>
<div class="table-wrap"><table><thead><tr><th>Case</th><th>Runs passed</th>
{"".join(f"<th>{_e(label)}</th>" for _, label, _ in QUALITY_METRICS)}<th>Tool calls</th><th>Time</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
<h2>What each case checked</h2>
{"".join(details)}
<h2>How it is scored</h2>
<section class="method">{method}
<div><b>Efficiency</b><p>Tool calls, tokens and time per question are measured on every run.
Cost uses Gemini 3.8 Flash list prices (${PRICE_INPUT_PER_M} input, ${PRICE_OUTPUT_PER_M} output
per million tokens) and leaves out the judge's own calls.</p></div></section>
<footer>A case passes a run when every scored metric meets its threshold. Recorded incidents are
hand-written examples of the demo project, so results are repeatable. Generated by evals/report.py.</footer>
</div></body></html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("result", type=Path)
    parser.add_argument("--out", type=Path, default=HERE / "report.html")
    parser.add_argument("--summary", type=Path, default=HERE / "results" / "latest.json")
    args = parser.parse_args()

    result = json.loads(args.result.read_text(encoding="utf-8"))
    if isinstance(result, str):  # some ADK versions store the JSON as a string
        result = json.loads(result)
    summary = summarize(
        result,
        json.loads(EVALSET.read_text(encoding="utf-8")),
        json.loads(CONFIG.read_text(encoding="utf-8")),
    )
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    args.out.write_text(render(summary), encoding="utf-8")
    print(
        f"{summary['cases_all_runs_passed']}/{summary['cases_total']} cases passed on every run; "
        f"report: {args.out}"
    )


if __name__ == "__main__":
    main()
