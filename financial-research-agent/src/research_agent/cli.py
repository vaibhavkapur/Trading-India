"""Command line interface: ingestion, queries, the offline demo and the validation report."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .config import PROJECT_ROOT, Settings, load_settings
from .container import Container, build_container
from .domain.errors import ErrorCode, ResearchError
from .domain.ids import IST, iso_utc, parse_timestamp
from .domain.models import BriefRequest, SearchRequest
from .domain.units import format_inr
from .services.evaluation import run_evaluation
from .services.loading import check_schema_version, read_json, validate
from .services.render import citation_problems, render_markdown
from .services.telemetry import configure_logging, new_correlation_id, set_correlation_id

ASSUMPTIONS = PROJECT_ROOT / "config" / "assumptions.v1.json"


def _emit(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _timestamp(text: Optional[str]) -> datetime:
    if text is None:
        return datetime.now(timezone.utc)
    try:
        return parse_timestamp(text)
    except ValueError as exc:
        raise ResearchError(
            ErrorCode.INVALID_INPUT,
            f"invalid timestamp {text!r}: use ISO-8601 with an offset, e.g. 2025-06-30T18:00:00+05:30",
        ) from exc


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _shown(path: Path) -> str:
    """A path relative to the project when possible, so output does not embed the user's home directory."""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


# --- commands ---------------------------------------------------------------------------------


def cmd_ingest(box: Container, args: argparse.Namespace) -> int:
    box.store.initialize()
    report = box.ingestion.ingest(Path(args.manifest) if args.manifest else box.settings.manifest)
    _emit(report.model_dump(mode="json"))
    return 3 if args.strict and report.counts["rejected"] else 0


def cmd_reset(box: Container, _: argparse.Namespace) -> int:
    box.store.reset()
    print(f"removed {box.settings.db_path}")
    return 0


def cmd_health(box: Container, _: argparse.Namespace) -> int:
    _emit(
        {
            "status": "ok",
            "version": __version__,
            "mode": box.settings.mode,
            **box.store.stats(),
            "counters": box.store.counters(),
        }
    )
    return 0


def cmd_resolve(box: Container, args: argparse.Namespace) -> int:
    try:
        on = date.fromisoformat(args.on) if args.on else datetime.now(IST).date()
    except ValueError as exc:
        raise ResearchError(ErrorCode.INVALID_INPUT, "--on must be a date such as 2025-06-30") from exc
    _emit(box.instruments.resolve(args.identifier, on).model_dump(mode="json"))
    return 0


def cmd_documents(box: Container, args: argparse.Namespace) -> int:
    as_of = _timestamp(args.as_of)
    issuer_id = (
        box.instruments.resolve(args.issuer, as_of.astimezone(IST).date()).issuer_id if args.issuer else None
    )
    _emit([d.model_dump(mode="json") for d in box.store.list_documents(issuer_id, as_of)])
    return 0


def cmd_search(box: Container, args: argparse.Namespace) -> int:
    request = validate(
        SearchRequest,
        {
            "query": args.query,
            "as_of": _timestamp(args.as_of),
            "issuer": args.issuer,
            "k": args.k,
            "channel": args.channel,
        },
        "search request",
    )
    _emit(box.search.search(request).model_dump(mode="json"))
    return 0


def cmd_brief(box: Container, args: argparse.Namespace) -> int:
    request = validate(
        BriefRequest,
        {
            "issuer": args.issuer,
            "as_of": _timestamp(args.as_of),
            "periods": args.period,
            "basis": args.basis,
            "metrics": args.metric or None,
            "topics": args.topic or [],
        },
        "brief request",
    )
    brief = box.briefs.build(request)
    text = (
        render_markdown(brief)
        if args.format == "markdown"
        else json.dumps(brief.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    )
    if args.out:
        _write(Path(args.out), text)
        print(f"wrote {args.out} ({brief.brief_id})")
    else:
        sys.stdout.write(text)
    return 0


def cmd_evidence(box: Container, args: argparse.Namespace) -> int:
    as_of = _timestamp(args.as_of) if args.as_of else None
    _emit(box.evidence.resolve(args.evidence_id, as_of).model_dump(mode="json"))
    return 0


def cmd_evaluate(box: Container, args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="fra-eval-") as workdir:
        result = run_evaluation(box.settings, Path(workdir))
    if args.out:
        _write(Path(args.out), json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        print(f"wrote {args.out}: {'PASS' if result['passed'] else 'FAIL'}")
    else:
        _emit(result)
    return 0 if result["passed"] else 1


def cmd_serve(box: Container, _: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(box), host=box.settings.host, port=box.settings.port, log_level="warning")
    return 0


# --- demo -------------------------------------------------------------------------------------


def _scenarios(settings: Settings) -> list[dict[str, Any]]:
    golden, _ = read_json(settings.golden, "golden corpus")
    check_schema_version(golden, "golden corpus")
    return golden["briefs"]


def cmd_demo(box: Container, args: argparse.Namespace) -> int:
    """Run the whole pipeline on the synthetic corpus in a throwaway store and explain what happened."""
    out = Path(args.out)
    with tempfile.TemporaryDirectory(prefix="fra-demo-") as workdir:
        demo = build_container(replace(box.settings, db_path=Path(workdir) / "demo.sqlite"))
        demo.store.initialize()
        print("Indian Financial Research Agent demo. Synthetic data, TRADING_MODE=fixture, no network.\n")

        first = demo.ingestion.ingest(demo.settings.manifest)
        second = demo.ingestion.ingest(demo.settings.manifest)
        print("1. Ingestion through the allowlisted source registry")
        print(f"   first run : {first.counts}")
        print(f"   second run: {second.counts}  (idempotent: nothing is re-ingested)")
        for outcome in first.outcomes:
            if outcome.outcome in ("rejected", "inaccessible"):
                print(f"   - {outcome.version_id}: {outcome.outcome} ({outcome.code})")
            elif outcome.diagnostics:
                print(f"   - {outcome.version_id}: ingested with diagnostics {outcome.diagnostics}")

        briefs = {}
        for scenario in _scenarios(demo.settings):
            request = validate(BriefRequest, scenario["request"], "demo request")
            brief = demo.briefs.build(request)
            markdown = render_markdown(brief)
            problems = citation_problems(brief, markdown)
            if problems:
                raise ResearchError(
                    ErrorCode.INTEGRITY_ERROR, "demo brief failed its citation audit", {"problems": problems}
                )
            briefs[scenario["name"]] = brief
            _write(
                out / f"{scenario['name']}.request.json",
                json.dumps(scenario["request"], indent=2, ensure_ascii=False) + "\n",
            )
            _write(
                out / f"{scenario['name']}.brief.json",
                json.dumps(brief.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            )
            _write(out / f"{scenario['name']}.brief.md", markdown)

        def claim(name: str, metric: str, period: str) -> Any:
            return next(
                c
                for c in briefs[name].claims
                if c.kind == "reported" and c.metric == metric and c.period.key == period
            )

        def codes(name: str) -> list[str]:
            return sorted({f.code for f in briefs[name].flags})

        after, before = briefs["zenfix_after_restatement"], briefs["zenfix_before_restatement"]
        revenue = claim("zenfix_after_restatement", "revenue_from_operations", "year:2025-03-31")
        print(
            "\n2. Exact lakh and crore normalisation (Zentara, FY2024-25 revenue from operations, consolidated)"
        )
        for observation in revenue.observations:
            print(
                f"   {observation.reported_text:>12} in ₹ {observation.reported_scale:<5} = ₹{format_inr(observation.value)}  [{observation.version_id}]"
            )
        print(
            f"   -> agree within the presentation's rounding; the brief states ₹{format_inr(revenue.value)} and cites both"
        )

        quarter_before = claim("zenfix_before_restatement", "net_profit", "quarter:2025-03-31")
        quarter_after = claim("zenfix_after_restatement", "net_profit", "quarter:2025-03-31")
        year_after = claim("zenfix_after_restatement", "net_profit", "year:2025-03-31")
        print("\n3. Point in time and restatement (Zentara, Q4 FY2024-25 net profit, consolidated)")
        print(
            f"   as of {iso_utc(before.request.as_of)}: ₹{format_inr(quarter_before.value)}  flags={codes('zenfix_before_restatement')}"
        )
        print(
            f"   as of {iso_utc(after.request.as_of)}: ₹{format_inr(quarter_after.value)}  flags={codes('zenfix_after_restatement')}"
        )
        superseded = [d.version_id for d in after.documents if d.role == "superseded"]
        print(f"   the superseded revision stays stored and cited: {superseded}")
        print(
            f"   FY2024-25 net profit after the restatement: {year_after.status} (the un-revised presentation disagrees), so no value is asserted"
        )
        later = sorted(
            d.version_id
            for d in demo.store.list_documents("iss-zenfix")
            if d.published_at > after.request.as_of
        )
        used = {d.version_id for d in after.documents}
        print(
            f"   filings published after the as-of time and therefore excluded: {later} (in brief: {sorted(used & set(later))})"
        )

        blocked = briefs["kavdemo_inaccessible_filing"]
        print("\n4. Failure scenario: a filing that could not be read (Kaveri, Q1 FY2025-26)")
        for flag in blocked.flags:
            if flag.code == "inaccessible_document":
                print(f"   {flag.severity}: {flag.message}")
        values = [
            c
            for c in blocked.claims
            if c.value is not None and c.period and c.period.key == "quarter:2025-06-30"
        ]
        print(
            f"   figures asserted for that quarter: {len(values)} (every metric is reported as missing instead)"
        )

        print("\n5. Failure scenario: undeclared unit and basis (Nilgiri)")
        print(f"   flags={codes('nilsamp_undeclared_unit_and_basis')}")
        print(
            f"   {claim('nilsamp_undeclared_unit_and_basis', 'revenue_from_operations', 'quarter:2025-03-31').statement}"
        )
        print(
            f"\nWrote {len(briefs) * 3} example files to {_shown(out)}. Every brief passed its citation audit."
        )
    return 0


# --- validation report ------------------------------------------------------------------------


def cmd_report(box: Container, args: argparse.Namespace) -> int:
    out = Path(args.out)
    with tempfile.TemporaryDirectory(prefix="fra-report-") as workdir:
        evaluation = run_evaluation(box.settings, Path(workdir))
    assumptions, _ = read_json(ASSUMPTIONS, "assumptions register")
    check_schema_version(assumptions, "assumptions register")
    report = {
        "schema_version": 1,
        "project": "financial-research-agent",
        "version": __version__,
        "generated_at": iso_utc(datetime.now(timezone.utc)),
        "passed": evaluation["passed"],
        "redaction": "The report contains synthetic fixture data only: no credentials, account identifiers or licensed data.",
        "evaluation": evaluation,
        "assumptions": assumptions["assumptions"],
        "known_issues": assumptions["known_issues"],
        "not_verified": assumptions["not_verified"],
    }
    _write(out / "validation_report.json", json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    _write(out / "validation_report.md", _report_markdown(report))
    print(
        f"wrote validation_report.json and validation_report.md to {_shown(out)}: {'PASS' if report['passed'] else 'FAIL'}"
    )
    return 0 if report["passed"] else 1


def _pairs(values: dict[str, Any]) -> str:
    return ", ".join(f"{key} {value}" for key, value in values.items())


def _report_markdown(report: dict[str, Any]) -> str:
    evaluation = report["evaluation"]
    extraction, citations, performance = (
        evaluation["extraction"],
        evaluation["citations"],
        evaluation["performance"],
    )
    lines = [
        "# Validation report",
        "",
        f"Generated {report['generated_at']} by `make report` (version {report['version']}, mode `{evaluation['mode']}`). "
        f"Overall result: **{'PASS' if report['passed'] else 'FAIL'}**.",
        "",
        report["redaction"],
        "",
        "## Required scenarios",
        "",
        "| Scenario | Result | Evidence |",
        "|---|---|---|",
    ]
    for name, result in evaluation["required_scenarios"].items():
        detail = _pairs({k.replace("_", " "): v for k, v in result.items() if k != "passed"})
        lines.append(f"| {name.replace('_', ' ')} | {'PASS' if result['passed'] else 'FAIL'} | {detail} |")
    lines += [
        "",
        "## Extraction and citations against the golden corpus",
        "",
        f"- Golden facts: {extraction['golden_facts']}; extracted: {extraction['extracted_facts']}; exact matches: {extraction['exact_matches']} "
        f"(precision {extraction['precision']}, recall {extraction['recall']}).",
        f"- Evidence verified against the source hash: {citations['evidence_verified_against_source_hash']} of {citations['facts']}; "
        f"quote contains the reported figure: {citations['quote_contains_reported_figure']} of {citations['facts']}.",
        f"- Document outcomes: {_pairs(evaluation['documents']['outcomes'])} (mismatches against golden: {len(evaluation['documents']['mismatches'])}).",
        f"- Rerun of the same manifest: {_pairs(evaluation['rerun_is_idempotent']['second_run_counts'])}.",
        "",
        "## Retrieval",
        "",
        "Rank of the expected passage for each golden query, searched as of the query's own point in time. "
        "The query set is small, so these figures describe this corpus and are not a general quality estimate.",
        "",
        "| Channel | Queries | Recall@1 | Recall@3 | Recall@5 | MRR |",
        "|---|---|---|---|---|---|",
    ]
    for channel, result in evaluation["retrieval"].items():
        lines.append(
            f"| {channel} | {result['queries']} | {result['recall_at_1']} | {result['recall_at_3']} | {result['recall_at_5']} | {result['mrr']} |"
        )
    lines += ["", "## Brief scenarios", "", "| Scenario | Result | Claims | Flags |", "|---|---|---|---|"]
    for brief in evaluation["briefs"]:
        lines.append(
            f"| {brief['name']} | {'PASS' if brief['passed'] else 'FAIL'} | {_pairs(brief['claims'])} | {', '.join(brief['flags']) or 'none'} |"
        )
    environment = performance["environment"]
    lines += [
        "",
        "## Performance observations",
        "",
        performance["note"],
        "",
        f"- Workload: {_pairs(performance['workload'])}.",
        f"- Ingest the corpus: {performance['ingest_corpus_ms']} ms.",
        f"- Hybrid search: {_pairs(performance['search_hybrid'])}.",
        f"- Build a brief: {_pairs(performance['build_brief'])}.",
        f"- Environment: Python {environment['python']}, SQLite {environment['sqlite']}, {environment['platform']}, embedder `{environment['embedder']}`.",
        "",
        "## Assumptions",
        "",
    ]
    lines += [f"- **{a['id']}** ({a['status']}): {a['statement']}" for a in report["assumptions"]]
    lines += ["", "## Known issues", ""]
    lines += [
        f"- **{issue['id']}** ({issue['status']}, found {issue['found_on']}): {issue['summary']} {issue['detail']}"
        for issue in report["known_issues"]
    ]
    lines += ["", "## Not verified", ""]
    lines += [f"- {item}" for item in report["not_verified"]]
    return "\n".join(lines) + "\n"


# --- entry point ------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="research-agent", description="Indian Financial Research Agent (fixture mode)."
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    ingest = commands.add_parser("ingest", help="ingest a manifest of hash-pinned documents")
    ingest.add_argument("--manifest", help="manifest path (default: the synthetic fixture corpus)")
    ingest.add_argument("--strict", action="store_true", help="exit 3 if any document is rejected")
    ingest.set_defaults(run=cmd_ingest)

    commands.add_parser("reset", help="delete the local store").set_defaults(run=cmd_reset)
    commands.add_parser("health", help="store statistics and counters").set_defaults(run=cmd_health)

    resolve = commands.add_parser("resolve", help="resolve an issuer id, ISIN, EXCHANGE:SYMBOL or symbol")
    resolve.add_argument("identifier")
    resolve.add_argument("--on", help="date for point-in-time symbol resolution (default: today in IST)")
    resolve.set_defaults(run=cmd_resolve)

    documents = commands.add_parser("documents", help="list document revisions published by a point in time")
    documents.add_argument("--issuer")
    documents.add_argument("--as-of")
    documents.set_defaults(run=cmd_documents)

    search = commands.add_parser("search", help="point-in-time hybrid search")
    search.add_argument("query")
    search.add_argument("--as-of")
    search.add_argument("--issuer")
    search.add_argument("-k", type=int, default=5)
    search.add_argument("--channel", choices=["hybrid", "lexical", "vector"], default="hybrid")
    search.set_defaults(run=cmd_search)

    brief = commands.add_parser("brief", help="build a cited research brief")
    brief.add_argument("--issuer", required=True)
    brief.add_argument("--as-of")
    brief.add_argument("--period", action="append", required=True, help="e.g. 'Q4 FY2024-25' (repeatable)")
    brief.add_argument("--basis", choices=["consolidated", "standalone"], default="consolidated")
    brief.add_argument(
        "--metric", action="append", help="catalog metric key (repeatable; default: catalog brief set)"
    )
    brief.add_argument("--topic", action="append", help="topic to quote passages for (repeatable)")
    brief.add_argument("--format", choices=["json", "markdown"], default="markdown")
    brief.add_argument("--out", help="write to a file instead of stdout")
    brief.set_defaults(run=cmd_brief)

    evidence = commands.add_parser("evidence", help="show and verify one evidence item")
    evidence.add_argument("evidence_id")
    evidence.add_argument("--as-of")
    evidence.set_defaults(run=cmd_evidence)

    evaluate = commands.add_parser("evaluate", help="grade the pipeline against the golden corpus")
    evaluate.add_argument("--out")
    evaluate.set_defaults(run=cmd_evaluate)

    demo = commands.add_parser("demo", help="run the offline demo and write example briefs")
    demo.add_argument("--out", default=str(PROJECT_ROOT / "examples"))
    demo.set_defaults(run=cmd_demo)

    report = commands.add_parser("report", help="write the machine-readable validation report")
    report.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    report.set_defaults(run=cmd_report)

    commands.add_parser("serve", help="start the local API on loopback").set_defaults(run=cmd_serve)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    set_correlation_id(new_correlation_id())
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        return args.run(build_container(settings), args)
    except ResearchError as exc:
        print(json.dumps({"error": exc.to_dict()}, ensure_ascii=False), file=sys.stderr)
        return 2
