"""Command-line entry point: `python -m pulse <command>`.

Each pipeline stage has its own command; `run` chains them, `deliver` publishes, and
`web` opens the local UI.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer
from pydantic import ValidationError

from pulse.config import Settings, load_env, load_settings
from pulse.runs import RunFolder, run_id_for

app = typer.Typer(
    name="pulse",
    help=(
        "Groww Weekly Review Pulse: public reviews -> themes -> one-page pulse "
        "-> Docs + Gmail draft (via MCP)."
    ),
    no_args_is_help=True,
    add_completion=False,
)

_state: dict = {}

@app.callback()
def main(
    config: Path = typer.Option(None, "--config", "-c", help="Path to settings.yaml."),
    run_id: str = typer.Option(None, "--run-id", help="ISO week to work on, e.g. 2026-W49."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output."),
) -> None:
    _state.update(config=config, run_id=run_id, verbose=verbose)
    import logging

    # Progress lines for long model runs (counts and statuses only, never review text).
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="  %(asctime)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "mcp", "anyio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _load() -> tuple[Settings, RunFolder]:
    env = load_env()
    try:
        settings = load_settings(_state.get("config"), env=env)
    except ValidationError as e:
        typer.secho(f"Invalid settings:\n{e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    except FileNotFoundError as e:
        typer.secho(f"Settings file not found: {e.filename}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    run = RunFolder(env.data_dir, _state.get("run_id") or run_id_for())
    return settings, run


@app.command()
def ingest(
    from_csv: Path = typer.Option(None, "--from-csv", help="Import reviews from a CSV export."),
) -> None:
    """Stage 1: fetch public reviews for the configured window."""
    from pulse.ingest.runner import IngestError, run_ingest

    settings, run = _load()
    typer.echo(f"[{run.run_id}] ingesting last {settings.window_weeks} weeks...")
    try:
        result = run_ingest(settings, run, from_csv=from_csv)
    except IngestError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None

    s = result.summary
    typer.echo(f"  window:  {s['window']['start'][:10]} -> {s['window']['end'][:10]}")
    for src in s["sources"]:
        line = (f"  {src['source']:<9} {src['status']:<14} kept {src['kept']:>5} "
                f"of {src['fetched']:>5} fetched, {src['pages']} page(s)")
        typer.echo(line + (f"  ({src['detail']})" if src["detail"] else ""))
    typer.echo(f"  total:   {s['total_reviews']} reviews "
               f"({s['duplicates_removed']} duplicates removed)")
    typer.echo("  per week: " + ", ".join(f"{w}={n}" for w, n in s["per_week"].items()))
    for w in result.warnings:
        typer.secho(f"  warning: {w}", fg=typer.colors.YELLOW)
    typer.echo(f"  wrote {run.path('raw')}")


@app.command()
def clean() -> None:
    """Stage 2: normalize, filter, dedupe and scrub PII."""
    from pulse.clean.runner import CleanError, run_clean

    settings, run = _load()
    typer.echo(f"[{run.run_id}] cleaning reviews...")
    try:
        result = run_clean(settings, run)
    except CleanError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None

    s = result.summary
    typer.echo(f"  raw -> clean: {s['raw_reviews']} -> {s['clean_reviews']}")
    typer.echo("  dropped: " + ", ".join(f"{k}={v}" for k, v in s["dropped"].items()))
    if s["dropped_languages"]:
        typer.echo("  dropped languages: "
                   + ", ".join(f"{k}={v}" for k, v in s["dropped_languages"].items()))
    typer.echo(f"  redacted: {s['redacted_reviews']} reviews "
               + str(s["redactions_by_kind"] or ""))
    typer.echo(f"  PII left after scrub: {s['pii_leftover_matches']}")
    for w in s["warnings"]:
        typer.secho(f"  warning: {w}", fg=typer.colors.YELLOW)
    typer.echo(f"  wrote {run.path('clean')}")


@app.command()
def theme(
    rediscover: bool = typer.Option(False, "--rediscover", help="Rebuild the theme list."),
    skip_agreement: bool = typer.Option(
        False, "--skip-agreement", help="Skip the 10% re-label consistency check (cheaper)."
    ),
) -> None:
    """Stage 3: discover up to 5 themes and label every review."""
    from pulse.config import load_env
    from pulse.llm import LLMError
    from pulse.theme.runner import ThemeError, run_theme

    settings, run = _load()
    typer.echo(f"[{run.run_id}] theming reviews with {settings.llm.model}...")
    try:
        result = run_theme(settings, run, load_env().data_dir, rediscover=rediscover,
                           check_agreement=not skip_agreement)
    except (ThemeError, LLMError) as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None

    for line in result.log:
        typer.echo(f"  {line}")
    t = result.themes
    typer.echo(f"  {'theme':<34} {'share':>6} {'avg★':>5} {'neg':>5} {'trend':>6} {'risk':>4}")
    for th in t.themes:
        avg = f"{th.avg_rating:.1f}" if th.avg_rating else "-"
        typer.echo(f"  {th.label[:34]:<34} {th.share:>6.0%} {avg:>5} {th.neg_share:>5.0%} "
                   f"{th.trend or '-':>6} {th.risk_count:>4}")
    typer.echo(f"  {'(general praise)':<34} {t.general_praise_share:>6.0%}")
    typer.echo(f"  {'(other)':<34} {t.other_share:>6.0%}")
    typer.echo(f"  watchlist (fraud / money-lost claims): {t.watchlist}")
    u = t.usage
    typer.echo(f"  LLM: {u.get('calls')} calls, {u.get('input_tokens')} in / "
               f"{u.get('output_tokens')} out tokens, est ${u.get('est_cost_usd')}")
    for w in t.warnings:
        typer.secho(f"  warning: {w}", fg=typer.colors.YELLOW)
    typer.echo(f"  wrote {run.path('themes')} and {run.path('spotcheck')}")


@app.command("select")
def select_cmd(
    no_llm: bool = typer.Option(
        False, "--no-llm", help="Pick quotes by rules only (no API call)."
    ),
) -> None:
    """Stage 4: pick the top 3 themes and one verbatim quote each."""
    from pulse.select.rank import score
    from pulse.select.runner import SelectError, run_select

    settings, run = _load()
    if no_llm:
        settings.selection.use_llm = False
    typer.echo(f"[{run.run_id}] selecting top themes and quotes...")
    try:
        result = run_select(settings, run)
    except SelectError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None

    sel = result.selection
    for k, t in enumerate(sel.top_themes, 1):
        typer.echo(f"  {k}. {t.label}  share {t.share:.0%}, neg {t.neg_share:.0%}, "
                   f"score {score(t):.3f}")
    for q in sel.quotes:
        typer.echo(f"  \"{q.text}\"  ({q.rating}★, {q.theme_id}, {len(q.text.split())} words)")
    typer.echo(f"  quote words: {sum(len(q.text.split()) for q in sel.quotes)} "
               f"(limit {settings.pulse.max_total_quote_words}); watchlist: {sel.watchlist}")
    for note in sel.notes:
        typer.secho(f"  note: {note}", fg=typer.colors.YELLOW)
    typer.echo(f"  wrote {run.path('selection')} and {run.path('quote_candidates')}")


@app.command()
def compose(
    deliver_empty: bool = typer.Option(
        False, "--deliver-empty", help="With no reviews, write a short 'no new reviews' note."
    ),
) -> None:
    """Stage 5-6: write the one-page pulse and run the validation gates."""
    from pulse.compose.runner import ComposeError, run_compose
    from pulse.llm import LLMError

    settings, run = _load()
    typer.echo(f"[{run.run_id}] composing the pulse...")
    try:
        result = run_compose(settings, run, deliver_empty=deliver_empty or None)
    except (ComposeError, LLMError) as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        if run.exists("pulse_rejected"):
            typer.echo(f"  rejected draft kept at {run.path('pulse_rejected')} (not delivered)")
        raise typer.Exit(1) from None

    for c in result.checks:
        mark = "ok  " if c.ok else ("FAIL" if c.hard else "warn")
        typer.echo(f"  [{mark}] {c.name}" + (f" — {c.detail}" if c.detail else ""))
    typer.echo(f"  attempts: {result.attempts}")
    typer.echo(f"  wrote {run.path('pulse')}\n")
    typer.echo(result.markdown)


@app.command()
def deliver(
    force: bool = typer.Option(
        False, "--force",
        help="Deliver again even if this week was already delivered (or its outcome is unknown).",
    ),
) -> None:
    """Stage 7: append to the Google Doc and create a Gmail draft, via MCP (never sends)."""
    import anyio

    from pulse.config import load_env, load_mcp_config
    from pulse.deliver.deliver import DeliveryError, deliver_async
    from pulse.deliver.mcp_client import McpError

    settings, run = _load()
    env = load_env()
    typer.echo(f"[{run.run_id}] delivering via MCP...")
    try:
        result = anyio.run(lambda: deliver_async(settings, env, run, load_mcp_config(),
                                                 data_dir=env.data_dir, force=force))
    except (DeliveryError, McpError, ValueError) as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None

    for step in (result.doc, result.draft):
        color = typer.colors.GREEN if step.status in ("done", "skipped") else typer.colors.RED
        name = "Google Doc " if step.name == "doc" else "Gmail draft"
        typer.secho(f"  {name}: {step.status}" + (f" — {step.detail}" if step.detail else ""),
                    fg=color)
    if result.doc_url:
        typer.echo(f"  doc: {result.doc_url}")
    if result.draft_id:
        typer.echo("  draft saved in Gmail > Drafts (not sent)")
    typer.echo(f"  wrote {run.path('delivery')}")
    if not result.ok:
        raise typer.Exit(1)


@app.command("check-mcp")
def check_mcp() -> None:
    """Connect to the MCP server and confirm every mapped tool exists (no writes)."""
    import anyio

    from pulse.config import load_env, load_mcp_config
    from pulse.deliver.deliver import check_mcp_async
    from pulse.deliver.mcp_client import McpError

    settings, _ = _load()
    load_env()
    try:
        cfg = load_mcp_config()
        tools = anyio.run(lambda: check_mcp_async(cfg, settings))
    except (McpError, ValueError) as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    typer.echo(f"  server: {cfg.server.url or cfg.server.command} ({cfg.server.transport})")
    typer.echo(f"  tools offered: {', '.join(tools)}")
    for op, tool in cfg.tools.items():
        typer.echo(f"  {op:<20} -> {tool}  ok")
    typer.secho("  MCP server ready (send tools are blocked).", fg=typer.colors.GREEN)


@app.command()
def run(
    from_stage: str = typer.Option("ingest", "--from-stage",
                                   help="Start here: ingest, clean, theme, select, compose."),
    to_stage: str = typer.Option("compose", "--to-stage", help="Stop after this stage."),
    from_csv: Path = typer.Option(None, "--from-csv", help="Ingest from a CSV export."),
    rediscover: bool = typer.Option(False, "--rediscover", help="Rebuild the theme list."),
    skip_agreement: bool = typer.Option(False, "--skip-agreement",
                                        help="Skip the label consistency check (cheaper)."),
    deliver_empty: bool = typer.Option(
        False, "--deliver-empty", help="With no reviews, write a short 'no new reviews' note."
    ),
) -> None:
    """Run the weekly pipeline: ingest -> clean -> theme -> select -> compose.

    Delivery stays a separate step (`deliver`, or the buttons in the web UI)."""
    from pulse.config import load_env
    from pulse.pipeline import PipelineError, run_pipeline

    settings, run_folder = _load()
    env = load_env()
    typer.echo(f"[{run_folder.run_id}] running {from_stage} -> {to_stage}...")
    try:
        rlog = run_pipeline(settings, env, run_id=run_folder.run_id, from_stage=from_stage,
                            to_stage=to_stage, from_csv=from_csv, rediscover=rediscover,
                            check_agreement=not skip_agreement,
                            deliver_empty=deliver_empty or None)
    except PipelineError as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    for s in rlog.stages:
        if s.status == "skipped":
            continue
        color = typer.colors.GREEN if s.status == "ok" else typer.colors.RED
        typer.secho(f"  {s.stage:<8} {s.status:<7} {s.seconds:>6.0f}s  "
                    + (s.error or json.dumps(s.detail)), fg=color)
    typer.echo(f"  wrote {run_folder.path('run_log')}")
    if rlog.status != "ok":
        raise typer.Exit(1)


@app.command()
def publish(
    url: str = typer.Option("https://ai-agent-mcp-production.up.railway.app", "--url",
                            help="The hosted API (Railway public domain)."),
) -> None:
    """Upload this week's cleaned results to the hosted server (needs PULSE_ADMIN_TOKEN).

    Sends only PII-scrubbed outputs (themes, labelled reviews, selection, pulse,
    summaries) and the theme list — never the raw reviews."""
    from pulse.config import load_env
    from pulse.web.importer import ImportError_, admin_token_from_env, collect
    from pulse.web.importer import publish as send

    _, run = _load()
    env = load_env()
    try:
        token = admin_token_from_env()
        body = collect(env.data_dir, run.run_id)
        size_kb = sum(len(v.encode()) for v in body.files.values()) // 1024
        typer.echo(f"[{run.run_id}] uploading {len(body.files)} files ({size_kb} KB)"
                   f"{' + theme list' if body.taxonomy else ''} to {url} ...")
        result = send(url, token, run.run_id, body)
    except ImportError_ as e:
        typer.secho(str(e), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    typer.secho(f"  published: {', '.join(result['files'])}", fg=typer.colors.GREEN)


@app.command()
def web(
    port: int = typer.Option(8765, "--port", help="Port for the local web UI."),
) -> None:
    """Open the local web UI: reviews, themes, the Google Doc and the Gmail draft."""
    import uvicorn

    from pulse.web.app import create_app

    typer.echo(f"Groww review pulse: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


@app.command()
def config() -> None:
    """Validate settings and print the effective configuration."""
    settings, run = _load()
    typer.echo(f"run id:     {run.run_id}")
    typer.echo(f"run folder: {run.root}")
    typer.echo(settings.model_dump_json(indent=2))
