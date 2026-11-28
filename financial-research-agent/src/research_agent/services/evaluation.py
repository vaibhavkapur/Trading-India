"""Golden-corpus evaluation of extraction, citations, retrieval and brief behaviour.

The golden file is written by ``scripts/generate_fixtures.py`` from its own ledgers and integer
arithmetic, so agreement here is evidence about the parser and extractor rather than a tautology.
Results are measurements on a small synthetic corpus, not production performance claims.
"""

from __future__ import annotations

import platform
import sqlite3
import statistics
import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from ..config import Settings
from ..domain.errors import ResearchError
from ..domain.ids import parse_timestamp
from ..domain.models import BriefRequest, SearchRequest
from ..domain.units import decimal_text
from .loading import check_schema_version, read_json
from .render import citation_problems, render_markdown

CHANNELS = ("lexical", "vector", "hybrid")
SEARCH_DEPTH = 5
TIMING_REPEATS = 15


def _milliseconds(function: Any, repeats: int) -> dict[str, float]:
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        function()
        samples.append((time.perf_counter() - start) * 1000)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "max_ms": round(max(samples), 3),
        "runs": repeats,
    }


def run_evaluation(settings: Settings, workdir: Path) -> dict[str, Any]:
    """Ingest the fixture corpus into a fresh store under ``workdir`` and grade it against the golden file."""
    from ..container import build_container  # local import: the container depends on this package's services

    workdir.mkdir(parents=True, exist_ok=True)
    container = build_container(replace(settings, db_path=workdir / "evaluation.sqlite"))
    container.store.reset()
    container.store.initialize()
    golden, _ = read_json(settings.golden, "golden corpus")
    check_schema_version(golden, "golden corpus")

    started = time.perf_counter()
    ingestion = container.ingestion.ingest(settings.manifest)
    ingest_ms = (time.perf_counter() - started) * 1000
    rerun = container.ingestion.ingest(settings.manifest)

    documents = _grade_documents(golden, ingestion)
    extraction, citations, conversion = _grade_facts(container, golden)
    retrieval, leaks = _grade_retrieval(container, golden)
    briefs = _grade_briefs(container, golden)

    numeric = sum(b["numeric_claims"] for b in briefs)
    by_name = {b["name"]: b for b in briefs}
    before, after = by_name.get("zenfix_before_restatement", {}), by_name.get("zenfix_after_restatement", {})
    blocked = by_name.get("kavdemo_inaccessible_filing", {})
    prior = container.store.get_document("zenfix-results-fy2025-q4@1")
    scenarios = {
        "every_numeric_claim_cites_evidence": {
            "passed": numeric > 0 and all(not b["citation_problems"] for b in briefs),
            "numeric_claims_checked": numeric,
            "citation_problems": sum(len(b["citation_problems"]) for b in briefs),
        },
        "lakh_crore_conversion_exact": {
            "passed": conversion["checked"] > 0 and conversion["inexact"] == 0,
            **conversion,
        },
        "no_future_filing_in_historical_report": {
            "passed": all(b["future_documents"] == 0 and not b["unexpected_documents"] for b in briefs)
            and leaks == 0,
            "briefs_checked": len(briefs),
            "future_documents_in_briefs": sum(b["future_documents"] for b in briefs),
            "future_passages_in_search": leaks,
        },
        "restatement_preserves_prior_version": {
            "passed": bool(
                prior is not None
                and prior.status == "available"
                and before.get("passed")
                and after.get("passed")
                and "zenfix-results-fy2025-q4@1" in after.get("superseded_documents", [])
            ),
            "prior_revision_stored": prior is not None and prior.status == "available",
            "prior_revision_cited_after_restatement": "zenfix-results-fy2025-q4@1"
            in after.get("superseded_documents", []),
        },
        "inaccessible_document_flagged_not_hallucinated": {
            "passed": bool(blocked.get("passed"))
            and blocked.get("numeric_claims_for_inaccessible_period") == 0,
            "flag_raised": "inaccessible_document" in blocked.get("flags", []),
            "numeric_claims_for_inaccessible_period": blocked.get("numeric_claims_for_inaccessible_period"),
        },
    }

    sample_search = SearchRequest(
        query="final dividend recommended per equity share",
        issuer="NSE:ZENFIX",
        as_of=parse_timestamp("2025-06-30T18:00:00+05:30"),
    )
    sample_brief = BriefRequest(
        issuer="NSE:ZENFIX",
        as_of=parse_timestamp("2025-06-30T18:00:00+05:30"),
        periods=["Q4 FY2024-25", "FY2024-25"],
    )
    stats = container.store.stats()
    performance = {
        "note": "Single-process wall-clock timings on the fixture corpus. Observations, not service-level targets.",
        "workload": {
            "seed": golden.get("seed"),
            "documents": sum(stats["documents"].values()),
            "facts": stats["facts"],
            "chunks": stats["chunks"],
        },
        "ingest_corpus_ms": round(ingest_ms, 3),
        "search_hybrid": _milliseconds(lambda: container.search.search(sample_search), TIMING_REPEATS),
        "build_brief": _milliseconds(lambda: container.briefs.build(sample_brief), TIMING_REPEATS),
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "sqlite": sqlite3.sqlite_version,
            "storage": "sqlite",
            "embedder": container.search.embedder.name,
        },
    }
    sections = {
        "documents": documents,
        "extraction": extraction,
        "citations": citations,
        "retrieval": retrieval,
        "briefs": briefs,
    }
    passed = (
        all(s["passed"] for s in scenarios.values())
        and documents["passed"]
        and extraction["passed"]
        and citations["passed"]
        and all(b["passed"] for b in briefs)
        and rerun.counts["ingested"] == 0
    )
    return {
        "schema_version": 1,
        "mode": settings.mode,
        "passed": passed,
        "required_scenarios": scenarios,
        "rerun_is_idempotent": {"passed": rerun.counts["ingested"] == 0, "second_run_counts": rerun.counts},
        **sections,
        "performance": performance,
    }


def _grade_documents(golden: dict[str, Any], ingestion: Any) -> dict[str, Any]:
    outcomes = {o.version_id: o for o in ingestion.outcomes}
    mismatches = []
    for expected in golden["documents"]:
        actual = outcomes.get(expected["version_id"])
        got = (
            None
            if actual is None
            else {
                "outcome": actual.outcome,
                "code": actual.code,
                "diagnostics": actual.diagnostics,
                "fact_count": actual.facts,
            }
        )
        want = {
            "outcome": expected["outcome"],
            "code": expected.get("code"),
            "diagnostics": expected["diagnostics"],
            "fact_count": expected["fact_count"],
        }
        if got != want:
            mismatches.append({"version_id": expected["version_id"], "expected": want, "actual": got})
    return {
        "passed": not mismatches and len(outcomes) == len(golden["documents"]),
        "expected": len(golden["documents"]),
        "outcomes": dict(Counter(o.outcome for o in ingestion.outcomes)),
        "mismatches": mismatches,
    }


def _grade_facts(
    container: Any, golden: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    stored = container.store.list_documents()
    facts = container.store.facts_for_versions([d.version_id for d in stored])
    extracted = {}
    evidence = {}
    for fact in facts:
        item = container.store.get_evidence(fact.evidence_id)
        evidence[fact.fact_id] = item
        key = (fact.version_id, item.locator.table_index, item.locator.row_label, fact.period.key)
        extracted[key] = fact
    expected = {(g["version_id"], g["table_index"], g["row_label"], g["period"]): g for g in golden["facts"]}

    exact, mismatches = 0, []
    conversion = {"checked": 0, "inexact": 0, "lakh": 0, "crore": 0}
    for key, want in expected.items():
        fact = extracted.get(key)
        got = None
        if fact is not None:
            got = {
                "metric": fact.metric,
                "basis": fact.basis,
                "unit": fact.unit,
                "value": decimal_text(fact.value) if fact.value is not None else None,
                "reported_text": fact.reported_text,
                "reported_scale": fact.reported_scale,
                "audit_status": fact.audit_status,
                "missing_reason": fact.missing_reason,
            }
        target = {
            name: want[name]
            for name in (
                "metric",
                "basis",
                "unit",
                "value",
                "reported_text",
                "reported_scale",
                "audit_status",
                "missing_reason",
            )
        }
        if want["value"] is not None and want["reported_scale"] in ("lakh", "crore"):
            conversion["checked"] += 1
            conversion[want["reported_scale"]] += 1
            if got is None or got["value"] != want["value"]:
                conversion["inexact"] += 1
        if got == target:
            exact += 1
        elif len(mismatches) < 20:
            mismatches.append({"key": list(key), "expected": target, "actual": got})
    unexpected = sorted(set(extracted) - set(expected))
    extraction = {
        "passed": exact == len(expected) and not unexpected,
        "golden_facts": len(expected),
        "extracted_facts": len(extracted),
        "exact_matches": exact,
        "precision": round(exact / len(extracted), 6) if extracted else 0.0,
        "recall": round(exact / len(expected), 6) if expected else 0.0,
        "unexpected_facts": [list(k) for k in unexpected[:20]],
        "mismatches": mismatches,
    }

    verified = quoted = 0
    failures = []
    for fact in facts:
        item = evidence[fact.fact_id]
        try:
            container.evidence.verify([item])
            verified += 1
        except ResearchError as exc:
            failures.append({"fact_id": fact.fact_id, "problem": exc.message})
            continue
        if fact.reported_text in item.quote and item.locator.row_label in item.quote:
            quoted += 1
    citations = {
        "passed": bool(facts) and verified == len(facts) and quoted == len(facts),
        "facts": len(facts),
        "evidence_verified_against_source_hash": verified,
        "quote_contains_reported_figure": quoted,
        "failures": failures[:20],
    }
    return extraction, citations, conversion


def _grade_retrieval(container: Any, golden: dict[str, Any]) -> tuple[dict[str, Any], int]:
    results: dict[str, Any] = {}
    leaks = 0
    for channel in CHANNELS:
        ranks = []
        per_query = []
        for query in golden["queries"]:
            request = SearchRequest(
                query=query["query"],
                issuer=query["issuer"],
                as_of=parse_timestamp(query["as_of"]),
                k=20,
                channel=channel,
            )
            hits = container.search.search(request).hits
            forbidden = set(query.get("must_not_return_versions", []))
            leaks += sum(1 for h in hits if h.evidence.version_id in forbidden)
            leaks += sum(1 for h in hits if h.evidence.published_at > request.as_of)
            if not query["expected"]:
                continue
            rank = next(
                (
                    n
                    for n, hit in enumerate(hits[:SEARCH_DEPTH], start=1)
                    if any(
                        hit.evidence.version_id == e["version_id"] and e["contains"] in hit.evidence.quote
                        for e in query["expected"]
                    )
                ),
                None,
            )
            ranks.append(rank)
            per_query.append({"query": query["query"], "rank": rank})
        total = len(ranks) or 1
        results[channel] = {
            "queries": len(ranks),
            "recall_at_1": round(sum(1 for r in ranks if r == 1) / total, 4),
            "recall_at_3": round(sum(1 for r in ranks if r and r <= 3) / total, 4),
            "recall_at_5": round(sum(1 for r in ranks if r) / total, 4),
            "mrr": round(sum(1 / r for r in ranks if r) / total, 4),
            "per_query": per_query,
        }
    return results, leaks


def _grade_briefs(container: Any, golden: dict[str, Any]) -> list[dict[str, Any]]:
    graded = []
    for scenario in golden["briefs"]:
        request = BriefRequest.model_validate(scenario["request"])
        brief = container.briefs.build(request)
        markdown = render_markdown(brief)
        claims = {f"{c.metric}|{c.period.key}": c for c in brief.claims if c.kind == "reported" and c.period}
        failures = []
        for key, want in scenario["claims"].items():
            claim = claims.get(key)
            value = decimal_text(claim.value) if claim is not None and claim.value is not None else None
            if claim is None or claim.status != want["status"] or value != want["value"]:
                failures.append(
                    f"claim {key}: expected {want}, got {None if claim is None else (claim.status, value)}"
                )
        flags = sorted({f.code for f in brief.flags})
        failures += [f"missing flag {code}" for code in scenario["flags_present"] if code not in flags]
        failures += [f"unexpected flag {code}" for code in scenario["flags_absent"] if code in flags]
        listed = {d.version_id for d in brief.documents}
        failures += [
            f"document not considered: {v}" for v in scenario["documents_present"] if v not in listed
        ]
        unexpected = [v for v in scenario["documents_absent"] if v in listed]
        future = sum(1 for d in brief.documents if d.published_at > request.as_of)
        future += sum(1 for e in brief.evidence.values() if e.published_at > request.as_of)
        problems = citation_problems(brief, markdown)
        blocked_periods = set(scenario.get("no_values_for_periods", []))
        leaked_values = sum(
            1 for c in brief.claims if c.value is not None and c.period and c.period.key in blocked_periods
        )
        if leaked_values:
            failures.append(
                f"{leaked_values} numeric claims for periods that only an inaccessible document covers"
            )
        graded.append(
            {
                "name": scenario["name"],
                "passed": not failures and not unexpected and not future and not problems,
                "brief_id": brief.brief_id,
                "claims": dict(Counter(c.status for c in brief.claims)),
                "numeric_claims": sum(1 for c in brief.claims if c.value is not None),
                "numeric_claims_for_inaccessible_period": leaked_values,
                "flags": flags,
                "documents": sorted(listed),
                "superseded_documents": sorted(
                    d.version_id for d in brief.documents if d.role == "superseded"
                ),
                "unexpected_documents": unexpected,
                "future_documents": future,
                "citation_problems": problems,
                "failures": failures,
            }
        )
    return graded
