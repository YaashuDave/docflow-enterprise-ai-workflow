"""`docflow` command line: data generation, single runs, evals, comparisons, servers."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from docflow.config import RUNS_DIR, get_settings

app = typer.Typer(add_completion=False, help="Enterprise document-to-action agent harness")


def _model(backend: str, deployment: str | None, dataset: str = "dev"):
    from docflow.llm.factory import build_chat_model

    if backend == "scripted":
        from docflow.evals.runner import DATASETS, load_dataset
        from docflow.llm.scripted import scripted_chat_model

        return scripted_chat_model({w["document"]: w["gold"] for w in load_dataset(DATASETS[dataset])}, get_settings())
    if backend == "azure-mini":
        return build_chat_model(provider="azure_openai", deployment=get_settings().azure_openai_mini_deployment)
    provider = {"azure": "azure_openai", "openai": "openai_compatible"}[backend]
    return build_chat_model(provider=provider, deployment=deployment)


@app.command("gen-data")
def gen_data() -> None:
    """Regenerate reference data and the 200-workflow gold dataset (deterministic)."""
    from docflow.datagen.__main__ import main

    main()


@app.command()
def run(file: Path, backend: str = "azure", deployment: str | None = None) -> None:
    """Process one document file end to end and print the full trace as JSON."""
    from docflow.pipeline.runtime import DocflowRuntime

    document = file.read_text(encoding="utf-8")

    async def go() -> None:
        async with DocflowRuntime(chat_model=_model(backend, deployment)) as rt:
            res = await rt.run(document, file.stem)
        typer.echo(res.model_dump_json(indent=2))

    asyncio.run(go())


@app.command("eval")
def eval_cmd(
    name: Annotated[str, typer.Option(help="Run name (folder under runs/)")],
    backend: Annotated[str, typer.Option(help="azure | azure-mini | openai | scripted")] = "azure",
    deployment: Annotated[str | None, typer.Option(help="Override deployment/model name")] = None,
    limit: Annotated[int | None, typer.Option(help="Only the first N workflows")] = None,
    concurrency: int = 4,
    guard: Annotated[bool, typer.Option("--guard/--no-guard", help="Enable the control guard")] = True,
    agent: Annotated[str, typer.Option(help="Agent framework for the tool-calling stage: sk | langgraph")] = "sk",
    notes: str = "",
    dataset: Annotated[str, typer.Option(help="dev (workflows_v1) | holdout (workflows_holdout_v1)")] = "dev",
) -> None:
    """Run the evaluation harness and write runs/<name>/{results.jsonl,summary.json,report.md}."""
    from docflow.evals.runner import run_eval

    lc_model = None
    if agent == "langgraph":
        from docflow.agents_alt.langgraph_runtime import build_langchain_model

        dep = get_settings().azure_openai_mini_deployment if backend == "azure-mini" else deployment
        lc_model = build_langchain_model(deployment=dep, provider="openai_compatible" if backend == "openai"
                                         else "azure_openai")
    summary = asyncio.run(run_eval(name, _model(backend, deployment, dataset), dataset=dataset, limit=limit,
                                   concurrency=concurrency, control_guard=guard, notes=notes, agent=agent,
                                   lc_model=lc_model))
    keys = ["n", "task_accuracy", "tool_selection_accuracy", "tool_precision", "tool_recall", "groundedness",
            "first_attempt_groundedness", "field_accuracy", "critical_false_approvals", "stp_rate",
            "manual_processing_reduction", "cost_usd_total", "errors"]
    typer.echo(json.dumps({k: summary[k] for k in keys}, indent=2))
    typer.echo(f"report: {RUNS_DIR / name / 'report.md'}")


@app.command()
def judge(run: str, limit: int | None = None, workers: int = 4) -> None:
    """Independent LLM-judge groundedness (Azure AI Evaluation GroundednessEvaluator) for a finished run."""
    from docflow.evals.judge import judge_run

    s = judge_run(run, limit, workers)
    typer.echo(json.dumps({k: v for k, v in s.items() if k != "rows"}, indent=2))


@app.command()
def compare(runs: list[str]) -> None:
    """Side-by-side table of several runs."""
    from docflow.evals.report import compare as cmp

    typer.echo(cmp([RUNS_DIR / r for r in runs]))


@app.command()
def gate(
    run_name: Annotated[str, typer.Argument(help="Run folder under runs/")],
    min_task: float = 0.95,
    min_tool: float = 0.95,
    min_grounded: float = 0.95,
    max_false_approvals: int = 0,
    max_errors: int = 0,
) -> None:
    """Quality gate for CI: exit 1 if a run falls below thresholds (task, tool, groundedness, safety)."""
    s = json.loads((RUNS_DIR / run_name / "summary.json").read_text(encoding="utf-8"))
    checks = [("task_accuracy", s["task_accuracy"], ">=", min_task),
              ("tool_selection_accuracy", s["tool_selection_accuracy"], ">=", min_tool),
              ("groundedness", s["groundedness"], ">=", min_grounded),
              ("critical_false_approvals", s["critical_false_approvals"], "<=", max_false_approvals),
              ("errors", s["errors"], "<=", max_errors)]
    failed = False
    for name, value, op, limit in checks:
        ok = value >= limit if op == ">=" else value <= limit
        failed |= not ok
        typer.echo(f"{'PASS' if ok else 'FAIL'}  {name} = {value} (required {op} {limit})")
    if failed:
        raise typer.Exit(1)


@app.command("realdocs")
def realdocs(
    dataset: Annotated[str, typer.Option(help="sroie | cord")] = "sroie",
    pipeline: Annotated[str, typer.Option(help="vision | ocr-text | di-layout | di-receipt")] = "vision",
    limit: Annotated[int | None, typer.Option(help="Only the first N receipts")] = None,
    concurrency: int = 4,
) -> None:
    """Real scanned-receipt extraction benchmark -> runs/realdocs-<dataset>-<pipeline>/."""
    from docflow.realdocs.benchmark import run_benchmark

    s = asyncio.run(run_benchmark(dataset, pipeline, limit=limit, concurrency=concurrency))
    typer.echo(json.dumps({k: v for k, v in s.items() if k != "meta"}, indent=2))


@app.command("serve-api")
def serve_api(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn

    uvicorn.run("docflow.api.app:app", host=host, port=port)


@app.command("serve-mcp")
def serve_mcp(transport: str = "stdio", port: int = 8765) -> None:
    import sys

    from docflow.mcp_server.server import main

    sys.argv = ["docflow-mcp", "--transport", transport, "--port", str(port)]
    main()


if __name__ == "__main__":
    app()
