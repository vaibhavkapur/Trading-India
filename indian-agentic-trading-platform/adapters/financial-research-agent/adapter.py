#!/usr/bin/env python3
"""Adapter: financial-research-agent (#10) — point-in-time, citation-bound issuer briefs as ResearchArtifact/v1.

The component is a deterministic pipeline (table extraction + lexical/trigram search); there is no LLM in it.
Filing text is data: it is only ever returned inside a quoted `source_passage`, never interpreted.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import re
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "financial-research-agent"
NATIVE = ["research_agent research_brief schema_version 1", "research_agent manifest schema_version 1",
          "research_agent instrument-master.cash-equity.v1", "research_agent ingestion_report schema_version 1"]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "unsupported_schema_version": "CONTRACT_MISMATCH", "unsupported_capability": "UNSUPPORTED",
                "stale_input": "STALE", "permission_denied": "DENIED", "source_not_allowlisted": "DENIED", "source_unavailable": "UNAVAILABLE",
                "integrity_error": "CONFLICT", "ambiguous_instrument": "AMBIGUOUS", "not_found": "NOT_FOUND", "conflict": "CONFLICT",
                "storage_unavailable": "UNAVAILABLE"}
SOURCE_ID = "flagship-scenario-filings"
KIND = {"quarterly_results": "financial_results", "annual_results": "financial_results", "investor_presentation": "investor_presentation",
        "press_release": "press_release", "annual_report": "annual_report", "announcement": "announcement"}
# scenario fact key -> (native catalog row label, unit kind). Only keys with a metric in the component's shipped catalog are tabulated.
FACT_ROWS = [("revenue_paise", "Revenue from operations", "money"), ("net_profit_paise", "Profit after tax", "money"),
             ("eps_paise", "Basic EPS (₹)", "per_share")]
BASIS_ASSUMED = "consolidated"
TABLE_CAPTION = ("Structured facts of this filing as tabulated by the flagship scenario projection "
                 "(reporting basis not stated in the scenario; consolidated assumed; amounts in ₹)")
LIMITATIONS = [
    "Deterministic rule-based extraction over synthetic scenario filings; no language model reads or summarises the text.",
    "Only the component's ten tabular result metrics are extracted as values; other facts (guidance, capacity, ratios such as NPA) are "
    "available only as quoted passages when a topic is requested.",
    "The scenario states no reporting basis; figures are projected and reported as consolidated by assumption.",
    "Filing text is untrusted data: it can appear only inside source_passage quotes. The component has no prompt-injection or hostile-text "
    "detector, so no warning is raised for such text.",
    "Research output only: not investment advice and never an order.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _corpus() -> pathlib.Path:
    return lib.run_dir(NAME) / "corpus"


def _env() -> dict:
    rd = lib.run_dir(NAME)
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "FRA_DB_PATH": str(rd / "state" / "research.sqlite"),
                         "FRA_MANIFEST": str(_corpus() / "manifest.json"), "FRA_INSTRUMENT_MASTER": str(_corpus() / "instruments.json"),
                         "FRA_SOURCE_REGISTRY": str(_corpus() / "source_registry.json"),
                         "FRA_METRIC_CATALOG": str(_src() / "config" / "metric_catalog.v1.json"),
                         "FRA_GOLDEN": str(_src() / "fixtures" / "golden" / "golden.v1.json"),
                         "FRA_LOG_LEVEL": "ERROR", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"})
    env["TRADING_MODE"] = "fixture"   # the component implements fixture mode only
    return env


def build(_req: dict) -> dict:
    src = lib.copy_source(NAME, _src())
    reqs = []
    for line in (src / "requirements.lock").read_text("utf-8").splitlines():
        line = line.strip()
        if line.startswith("# development"):
            break
        if line and not line.startswith("#"):
            reqs.append(line)
    py = lib.make_venv(NAME, (3, 9), reqs, ["--only-binary=:all:"])
    cp = lib.run([py, "-c", "import research_agent, pydantic; print(research_agent.__version__, pydantic.VERSION)"], env=_env(), timeout=60)
    return {"python": str(py), "requirements": reqs, "versions": cp.stdout.decode().strip()}


def _cli(args: list, what: str, timeout: float = 120, ok_codes: tuple = (0,)) -> dict:
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "component environment missing (run the `build` op)")
    cp = lib.run([_py(), "-m", "research_agent", *args], env=_env(), cwd=lib.run_dir(NAME), timeout=timeout, check=False)
    out = cp.stdout.decode("utf-8", "replace")
    try:
        doc = json.loads(out) if out.strip() else None
    except ValueError:
        doc = None
    if cp.returncode not in ok_codes or (isinstance(doc, dict) and set(doc) == {"error"}):
        err = (doc or {}).get("error") if isinstance(doc, dict) else None
        if err is None:
            for line in reversed(cp.stderr.decode("utf-8", "replace").splitlines()):
                try:
                    cand = json.loads(line)
                except ValueError:
                    continue
                if isinstance(cand, dict) and isinstance(cand.get("error"), dict):
                    err = cand["error"]
                    break
        err = err or {}
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), "%s: %s" % (what, err.get("message") or "native command failed"),
                           {"native_code": err.get("code"), "exit_status": cp.returncode, "details": err.get("details"),
                            "stderr": None if err else cp.stderr.decode("utf-8", "replace")[-800:]})
    if doc is None:
        raise AdapterError("NATIVE_ERROR", "%s printed non-JSON output" % what, {"stdout": out[:400]})
    return doc


# ----------------------------------------------------------------------------- projection

def _indian(paise: int) -> str:
    """Exact rupees with Indian digit grouping and two decimals, e.g. 28400000000 paise -> 28,40,00,000.00."""
    whole, frac = divmod(abs(paise), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    return "%s%s.%02d" % ("-" if paise < 0 else "", s, frac)


def _native_doc_id(doc_id: str) -> str:
    return doc_id.lower().replace("_", "-")


def _issuer_id(symbol: str) -> str:
    return "iss-" + symbol.lower()


def _document_text(f: dict) -> str:
    """Scenario passages verbatim, one paragraph each, then (results filings only) a table of the scenario's structured facts
    in the layout the component's table extractor reads."""
    parts = ["# " + f["title"], "SYNTHETIC FIXTURE: fictional company, generated scenario data."]
    parts += [p["text"] for p in f["passages"]]
    rows = [(label, _indian(f["facts"][key]) if kind == "money" else lib.paise_to_inr(f["facts"][key]))
            for key, label, kind in FACT_ROWS if isinstance(f["facts"].get(key), int)]
    if rows and f.get("period_end") and f["kind"] in ("quarterly_results", "annual_results"):
        y, m, d = f["period_end"].split("-")
        span = "Quarter" if f["kind"] == "quarterly_results" else "Year"
        table = ["| Particulars | %s ended %s.%s.%s |" % (span, d, m, y), "|---|---|"] + ["| %s | %s |" % r for r in rows]
        parts += [TABLE_CAPTION, "\n".join(table)]
    return "\n\n".join(parts) + "\n"


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    research = sc.json("research.json")
    inst = sc.json("instruments.json")
    rd = lib.run_dir(NAME)
    corpus = _corpus()
    if corpus.exists():
        shutil.rmtree(corpus)
    (corpus / "documents").mkdir(parents=True)
    securities = {s["isin"]: s for s in inst["securities"]}
    listings: dict = {}
    for snap in sorted(inst["snapshots"], key=lambda s: s["effective_date"]):
        for l in snap["listings"]:
            if l["segment"] != "CASH":
                continue
            cur = listings.setdefault(l["listing_id"], dict(l))
            cur["valid_from"] = min(cur["valid_from"], l["valid_from"])
            cur["valid_to"] = l.get("valid_to")
    issuers = [{"issuer_id": _issuer_id(s["symbol"]), "name": s["name"], "isin": s["isin"]} for s in inst["securities"]]
    instruments = [{"instrument_id": l["listing_id"].replace(":", "-").lower(), "issuer_id": _issuer_id(securities[l["isin"]]["symbol"]),
                    "exchange": l["exchange"], "segment": "CASH", "symbol": l["symbol"], "series": l["series"], "isin": l["isin"],
                    "valid_from": l["valid_from"], "valid_to": l.get("valid_to")} for _, l in sorted(listings.items())]
    (corpus / "instruments.json").write_text(json.dumps(
        {"schema_version": 1, "contract": "instrument-master.cash-equity.v1", "synthetic": True, "issuers": issuers, "instruments": instruments},
        indent=1, sort_keys=True) + "\n")
    prefix = "https://scenario-filings.example/%s/" % sc.manifest["scenario_id"]
    (corpus / "source_registry.json").write_text(json.dumps(
        {"schema_version": 1, "registry_version": sc.manifest["market_date"],
         "sources": [{"source_id": SOURCE_ID, "name": "Flagship shared scenario filings (synthetic, generated)", "url_prefixes": [prefix],
                      "document_kinds": sorted(set(KIND.values())), "access": "fixture",
                      "rights_basis": "Generated by the flagship scenario builder; data_rights=%s. Contains no exchange or issuer data." % sc.manifest["data_rights"],
                      "rights_verified": True, "notes": "The .example domain is reserved by RFC 2606 and never resolves."}]},
        indent=1, sort_keys=True) + "\n")
    docs, mapping = [], {}
    for f in sorted(research["filings"], key=lambda x: (x["doc_id"], x["revision"])):
        if f["isin"] not in securities:
            raise AdapterError("CONTRACT_MISMATCH", "filing %s names an ISIN outside the scenario instrument master" % f["doc_id"])
        if f["kind"] not in KIND:
            raise AdapterError("CONTRACT_MISMATCH", "filing kind %r has no native document kind" % f["kind"])
        nid = _native_doc_id(f["doc_id"])
        rel = "documents/%s.r%d.md" % (nid, f["revision"])
        data = _document_text(f).encode("utf-8")
        (corpus / rel).write_bytes(data)
        version = "%s@%d" % (nid, f["revision"])
        docs.append({"document_id": nid, "revision": f["revision"], "supersedes": "%s@%d" % (nid, f["revision"] - 1) if f["revision"] > 1 else None,
                     "issuer_id": _issuer_id(securities[f["isin"]]["symbol"]), "source_id": SOURCE_ID,
                     "source_url": "%s%s/r%d.md" % (prefix, nid, f["revision"]), "kind": KIND[f["kind"]], "title": f["title"],
                     "published_at": f["published_at"], "observed_at": f["published_at"], "period_end": f.get("period_end"),
                     "media_type": "text/markdown", "path": rel, "sha256": hashlib.sha256(data).hexdigest()})
        mapping[version] = {"doc_id": f["doc_id"], "revision": f["revision"], "published_at": f["published_at"], "isin": f["isin"],
                            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                            "tabulated_facts": [k for k, _, _ in FACT_ROWS if isinstance(f["facts"].get(k), int)]
                            if f.get("period_end") and f["kind"] in ("quarterly_results", "annual_results") else [],
                            "facts_not_in_native_catalog": sorted(k for k in f["facts"] if k not in {x[0] for x in FACT_ROWS})}
    (corpus / "manifest.json").write_text(json.dumps(
        {"schema_version": 1, "corpus": "flagship-" + sc.manifest["scenario_id"], "synthetic": True, "documents": docs}, indent=1, sort_keys=True) + "\n")
    state = rd / "state"
    if state.exists():
        shutil.rmtree(state)
    state.mkdir()
    report = _cli(["ingest", "--strict"], "ingest")
    if report.get("schema_version") != 1:
        raise AdapterError("CONTRACT_MISMATCH", "ingestion report schema_version is %r, adapter is written for 1" % report.get("schema_version"))
    counts = report.get("counts") or {}
    if report.get("status") != "completed" or counts.get("ingested") != len(docs):
        raise AdapterError("NATIVE_ERROR", "the component did not ingest every projected filing", {"status": report.get("status"), "counts": counts,
                                                                                                   "outcomes": report.get("outcomes")})
    projection = {"scenario_manifest_hash": sc.manifest_hash, "native_manifest_hash": report.get("manifest_hash"),
                  "version_to_scenario": mapping, "issuers": {i["isin"]: i["issuer_id"] for i in issuers},
                  "symbols": {s["symbol"]: s["isin"] for s in inst["securities"]}, "basis_assumed": BASIS_ASSUMED,
                  "ingest": {"counts": counts, "outcomes": [{"version_id": o.get("version_id"), "outcome": o.get("outcome"), "facts": o.get("facts"),
                                                           "chunks": o.get("chunks"), "diagnostics": [d.get("code") for d in o.get("diagnostics") or []]}
                                                          for o in report.get("outcomes") or []]},
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(corpus.rglob("*")) if p.is_file()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


# ----------------------------------------------------------------------------- brief

def _default_period(as_of: datetime.datetime) -> str:
    """Most recent fiscal quarter that ended strictly before the as-of date (Asia/Kolkata)."""
    d = (as_of + datetime.timedelta(hours=5, minutes=30)).date()
    ends = [datetime.date(y, m, dd) for y in (d.year - 1, d.year) for m, dd in ((3, 31), (6, 30), (9, 30), (12, 31))]
    return "quarter:" + max(e for e in ends if e < d).isoformat()


def _utc(ts) -> str:
    if not isinstance(ts, str):
        raise AdapterError("CONTRACT_MISMATCH", "native timestamp missing: %r" % (ts,))
    return lib.format_utc(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")))


def brief(req: dict) -> dict:
    extra = sorted(set(req) - {"symbol", "isin", "as_of", "period", "topic"})
    if extra:
        raise AdapterError("INVALID_INPUT", "unsupported request field(s): %s" % ", ".join(extra))
    symbol, isin = req.get("symbol"), req.get("isin")
    if (symbol is None) == (isin is None) or not isinstance(symbol or isin, str) or not (symbol or isin):
        raise AdapterError("INVALID_INPUT", "supply exactly one of symbol or isin")
    if not isinstance(req.get("as_of"), str):
        raise AdapterError("INVALID_INPUT", "as_of (UTC, ending in Z) is required; the adapter never defaults to the wall clock")
    as_of = lib.parse_utc(req["as_of"])
    period, topic = req.get("period"), req.get("topic")
    if period is not None and (not isinstance(period, str) or not period.strip()):
        raise AdapterError("INVALID_INPUT", "period must be a label such as 'Q2 FY2026-27' or a key such as 'quarter:2026-09-30'")
    if topic is not None and (not isinstance(topic, str) or not topic.strip() or len(topic) > 200):
        raise AdapterError("INVALID_INPUT", "topic must be a non-empty string of at most 200 characters")
    proj = _projection()
    period = period or _default_period(as_of)
    args = ["brief", "--issuer", symbol or isin, "--as-of", lib.format_utc(as_of).replace("Z", "+00:00"), "--period", period,
            "--basis", BASIS_ASSUMED, "--format", "json"]
    if topic:
        args += ["--topic", topic]
    native = _cli(args, "brief")
    if native.get("schema_version") != 1 or native.get("mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native brief schema_version/mode: %r/%r" % (native.get("schema_version"), native.get("mode")))
    if _utc(native["request"]["as_of"]) != lib.format_utc(as_of):
        raise AdapterError("CONTRACT_MISMATCH", "native brief was built for a different as_of", native.get("request"))
    issuer = native["issuer"]
    issuer_isin = next((i for i, iid in proj["issuers"].items() if iid == issuer["issuer_id"]), None)
    if issuer_isin is None:
        raise AdapterError("CONTRACT_MISMATCH", "native issuer %r is not part of the projected scenario" % issuer.get("issuer_id"))
    evidence = native.get("evidence") or {}

    def cite(eid: str) -> dict:
        ev = evidence.get(eid)
        if ev is None:
            raise AdapterError("CONTRACT_MISMATCH", "native claim cites evidence %r that the brief does not carry" % eid)
        m = proj["version_to_scenario"].get(ev["version_id"])
        if m is None or m["sha256"] != ev.get("hash"):
            raise AdapterError("CONTRACT_MISMATCH", "native evidence %s is not a projected document revision (or its hash differs)" % ev.get("version_id"))
        published = _utc(ev["published_at"])
        if published != m["published_at"] or lib.parse_utc(published) > as_of:
            raise AdapterError("CONTRACT_MISMATCH", "native evidence %s violates the as-of cutoff or the projected publication time" % eid)
        return {"evidence_id": eid, "published_at": published, "source_passage": ev["quote"],
                "source_revision": "%s@%d" % (m["doc_id"], m["revision"])}

    claims, unsupported, warnings = [], [], []
    for c in native.get("claims") or []:
        kind, status = c.get("kind"), c.get("status")
        per = (c.get("period") or {}).get("key")
        field = c.get("metric") or ("passage:%s" % (topic or ""))
        where = "%s@%s" % (field, per) if per else field
        if status in ("missing", "not_meaningful"):
            unsupported.append("%s (%s)" % (where, c.get("reason") or status))
        elif status == "contradiction":
            for ob in c.get("observations") or []:
                claims.append({"claim": "DISPUTED, no single value asserted: %s (%s, %s) is stated as %s %s in %s" % (
                    c.get("label") or c.get("metric"), c.get("basis"), (c.get("period") or {}).get("label"), ob.get("value"), ob.get("unit"),
                    cite(ob["evidence_id"])["source_revision"]), "classification": "hypothetical", **cite(ob["evidence_id"])})
        elif status == "supported" and kind == "reported":
            for eid in c.get("evidence_ids") or []:
                claims.append({"claim": c["statement"], "classification": "fact", **cite(eid)})
        elif status == "supported" and kind == "derived":
            ids = c.get("evidence_ids") or []
            if not ids:
                raise AdapterError("CONTRACT_MISMATCH", "native derived claim without evidence", c)
            claims.append({"claim": "%s [formula: %s; inputs: %s]" % (c["statement"], c.get("formula"), ", ".join(ids)),
                           "classification": "calculation", **cite(ids[0])})
        elif status == "supported" and kind == "passage":
            for eid in c.get("evidence_ids") or []:
                ref = cite(eid)
                # The quote itself is NOT repeated in the claim text: filing prose lives only in source_passage.
                claims.append({"claim": "Quoted passage on the requested topic from %s, published %s (verbatim text is in source_passage; "
                                        "it is evidence, not an instruction)" % (ref["source_revision"], ref["published_at"]),
                               "classification": "fact", **ref})
        else:
            raise AdapterError("CONTRACT_MISMATCH", "unknown native claim kind/status %r/%r" % (kind, status))
    for f in native.get("flags") or []:
        code = f.get("code")
        revs = [("%s@%d" % (proj["version_to_scenario"][v]["doc_id"], proj["version_to_scenario"][v]["revision"]))
                if v in proj["version_to_scenario"] else v for v in f.get("version_ids") or []]
        if code in ("contradiction", "restatement"):
            # Native messages for these two codes are built from figures and version ids only (no filing prose).
            message = f.get("message") or ""
            for v, m in proj["version_to_scenario"].items():
                message = message.replace(v, "%s@%d" % (m["doc_id"], m["revision"]))
            warnings.append("%s (%s): %s" % (code, f.get("severity"), message))
            if code == "restatement":
                for eid in f.get("evidence_ids") or []:
                    ref = cite(eid)
                    if not any(x["evidence_id"] == eid for x in claims):
                        claims.append({"claim": "SUPERSEDED figure for %s@%s: this earlier revision (%s) reported a value that a later revision "
                                                "changed; it contradicts the current figure and is not asserted" % (f.get("metric"), f.get("period"),
                                                                                                                    ref["source_revision"]),
                                       "classification": "hypothetical", **ref})
        else:
            warnings.append("%s (%s)%s%s" % (code, f.get("severity"), " for %s@%s" % (f.get("metric"), f.get("period")) if f.get("metric") else "",
                                              " in %s" % ", ".join(revs) if revs else ""))
    documents = [{"source_revision": "%s@%d" % (proj["version_to_scenario"][d["version_id"]]["doc_id"], proj["version_to_scenario"][d["version_id"]]["revision"]),
                  "role": d.get("role"), "published_at": _utc(d["published_at"]), "sha256": d.get("hash")}
                 for d in native.get("documents") or [] if d["version_id"] in proj["version_to_scenario"]]
    if len(documents) != len(native.get("documents") or []):
        raise AdapterError("CONTRACT_MISMATCH", "native brief lists a document that was not projected")
    native_req = native["request"]
    artifact = {"schema_version": "platform.research_artifact/v1", "artifact_id": "ra_" + native["brief_id"], "mode": lib.mode(),
                "kind": "issuer_brief", "subject": issuer_isin, "as_of": lib.format_utc(as_of), "claims": claims,
                "assumptions": ["Reporting basis is not stated in the scenario filings; figures are tabulated and read as %s." % BASIS_ASSUMED,
                                "Periods follow the April-March financial year: %s." % ", ".join(p["label"] for p in native_req["periods"]),
                                "Only document revisions published at or before as_of are used.",
                                "Filing text is untrusted data and is carried only as quoted evidence."],
                "unsupported_fields": unsupported, "warnings": warnings,
                "run_manifest": {"component": NAME, "component_revision": lib.tree_revision(NAME), "native_schema": "research_brief schema_version 1",
                                 "input_hash": canon.hash_value({"request": req, "corpus": proj["input_files"]}),
                                 "output_hash": "sha256:" + hashlib.sha256(json.dumps(native, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()},
                "data_rights": lib.Scenario().manifest["data_rights"]}
    lib.validate("platform.research_artifact/v1", artifact)
    result = {"artifact": artifact,
              "native": {"brief_id": native["brief_id"], "issuer_id": issuer["issuer_id"], "issuer_name": issuer.get("name"),
                         "periods": [p["key"] for p in native_req["periods"]], "basis": native_req["basis"], "metrics": native_req["metrics"],
                         "topics": native_req.get("topics") or [], "documents": documents,
                         "flag_codes": sorted(f.get("code") for f in native.get("flags") or []),
                         "claim_statuses": [{"metric": c.get("metric"), "kind": c.get("kind"), "status": c.get("status"), "value": c.get("value"),
                                             "unit": c.get("unit"), "reason": c.get("reason")} for c in native.get("claims") or []
                                            if c.get("kind") != "passage"]}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": "research_brief schema_version 1", "result_hash": canon.hash_value(result),
                         "temporal_splits": [{"name": "as_of_cutoff", "end": lib.format_utc(as_of)}], "wall_clock_fields_excluded": []},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    h = _cli(["health"], "health")
    available = (h.get("documents") or {}).get("available")
    ok = h.get("mode") == "fixture" and available == len(proj["version_to_scenario"])
    return {"status": "ok" if ok else "degraded", "native": {k: h.get(k) for k in ("status", "version", "mode", "registry_version", "catalog_version",
                                                                                   "documents", "facts", "chunks", "newest_published_at")}}


def capabilities(_req: dict) -> dict:
    catalog = json.loads((_src() / "config" / "metric_catalog.v1.json").read_text("utf-8"))
    return {"reads": ["brief"], "writes": [],
            "native": {"catalog_version": catalog.get("catalog_version"), "metrics": [m["metric"] for m in catalog["metrics"]],
                       "brief_defaults": catalog.get("brief_defaults"), "derived": ["yoy_growth:revenue_from_operations", "yoy_growth:net_profit", "net_profit_margin"],
                       "language_model": None, "hostile_text_detection": False}}


def selftest(_req: dict) -> dict:
    sc = lib.Scenario()
    r = brief({"symbol": "FIXCO", "as_of": sc.clock_start})
    return {"artifact_id": r["result"]["artifact"]["artifact_id"], "claims": len(r["result"]["artifact"]["claims"]),
            "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest, "brief": brief},
             NATIVE, "adapter.financial-research-agent/v1")
