#!/usr/bin/env python3
"""Adapter: market-intelligence-agent (#13) — dated extractive market brief as ResearchArtifact/v1.

The component is a deterministic digest: a claim is the verbatim quote of a feed event that was available at the cutoff.
It has no language model, no contradiction detection and no symbol resolution.
"""
from __future__ import annotations

import datetime
import decimal
import hashlib
import json
import pathlib
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
import iatp_adapter as lib  # noqa: E402
from iatp_adapter import AdapterError, canon  # noqa: E402

NAME = "market-intelligence-agent"
NATIVE = ["market_intelligence brief schema_version 1", "market_intelligence source registry schema_version 1",
          "market_intelligence feed schema_version 1"]
NATIVE_CODES = {"invalid_input": "INVALID_INPUT", "missing_capability": "UNSUPPORTED", "permission_denied": "DENIED",
                "source_unavailable": "UNAVAILABLE"}
CLASSIFICATION = {"fact": "fact", "opinion": "opinion", "unverified": "hypothetical"}
WINDOW_MINUTES = 24 * 60          # the component's fixed look-back window
ASSUMED_KIND = "fact"
LIMITATIONS = [
    "Extractive digest of synthetic scenario bulletins: every claim is a verbatim quote of one bulletin; nothing is summarised or inferred.",
    "No contradiction detection: two bulletins that disagree are returned as two independent claims without any flag.",
    "No symbol, ISIN or issuer resolution: `watch` is a plain token match on instrument tags, and the scenario bulletins carry none.",
    "The fact/opinion label is an input of the component, not something it works out; scenario bulletins carry no label and are projected as fact "
    "(reported by the named source).",
    "Fixed 24 hour look-back and at most 12 claims per brief (native limits).",
    "Research output only: not investment advice and never an order.",
]


def _src() -> pathlib.Path:
    return lib.build_dir(NAME) / "src"


def _py() -> pathlib.Path:
    return lib.build_dir(NAME) / "venv" / "bin" / "python"


def _input() -> pathlib.Path:
    return lib.run_dir(NAME) / "input"


def _env() -> dict:
    env = lib.clean_env({"PYTHONPATH": str(_src() / "src"), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"})
    env["TRADING_MODE"] = "fixture"   # the component implements fixture mode only
    return env


def build(_req: dict) -> dict:
    lib.copy_source(NAME, _src())
    py = lib.make_venv(NAME, (3, 9))   # standard library only: an empty isolated interpreter
    cp = lib.run([py, "-c", "import market_intelligence, sys; print('%d.%d' % sys.version_info[:2])"], env=_env(), timeout=60)
    return {"python": str(py), "python_version": cp.stdout.decode().strip(), "requirements": []}


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]
    if not s:
        raise AdapterError("CONTRACT_MISMATCH", "cannot derive a native source id from %r" % text)
    return s


def project(_req: dict) -> dict:
    sc = lib.Scenario()
    bulletins = sc.json("research.json")["bulletins"]
    rd = lib.run_dir(NAME)
    inp = _input()
    if inp.exists():
        shutil.rmtree(inp)
    (inp / "feeds").mkdir(parents=True)
    names: list = []
    for b in bulletins:
        if b["source"] not in names:
            names.append(b["source"])
    sources = [{"source_id": _slug(n), "name": n, "priority": i + 1, "freshness_minutes": WINDOW_MINUTES, "format": "api-json",
                "capability": "fixture-read", "rights": "synthetic-only"} for i, n in enumerate(names)]
    cal = sc.json("calendar.json")
    (inp / "sources.json").write_text(json.dumps({"schema_version": 1, "mode": "fixture", "daily_cutoff_ist": cal["session_open_ist"][:5],
                                                  "sources": sources}, indent=1, sort_keys=True) + "\n")
    evidence, src_map = {}, {}
    for s in sources:
        mine = sorted((b for b in bulletins if b["source"] == s["name"]), key=lambda b: (b["published_at"], b["bulletin_id"]))
        events = []
        for b in mine:
            kind = b.get("kind", ASSUMED_KIND)
            if kind not in CLASSIFICATION:
                raise AdapterError("CONTRACT_MISMATCH", "bulletin %s has kind %r, which the component does not know" % (b["bulletin_id"], kind))
            quote = b["passage"]
            doc = _slug(b["bulletin_id"])
            events.append({"schema_version": 1, "kind": kind, "event_time": b["published_at"], "observed_at": b["published_at"],
                           "ingested_at": b["published_at"], "tags": [], "instruments": [], "origin_story": None, "scheduled_for": None,
                           "embargo_until": None, "document_text": None,
                           "evidence": {"schema_version": 1, "kind": "passage", "evidence_id": b["bulletin_id"], "document_id": doc,
                                        "version_id": doc + "@1", "revision": 1, "source_id": s["source_id"],
                                        "source_url": "fixture://%s/%s" % (s["source_id"], doc), "title": b["headline"],
                                        "published_at": b["published_at"], "hash": "sha256:" + hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                                        "start": 0, "end": len(quote), "quote": quote, "locator": None}})
            evidence[b["bulletin_id"]] = {"native_version_id": doc + "@1", "source_id": s["source_id"], "published_at": b["published_at"],
                                          "kind": kind, "kind_from_scenario": "kind" in b,
                                          "passage_sha256": "sha256:" + hashlib.sha256(quote.encode("utf-8")).hexdigest()}
        # The scenario has no source health probes. The only evidence that a source was alive is that it published, so each
        # publication instant is projected as an `ok` check; with freshness = the 24 h window, a source with no bulletin in
        # the window is reported by the component's own coverage logic (stale_input / source_unavailable).
        feed = {"schema_version": 1, "source_id": s["source_id"], "checks": [{"at": b["published_at"], "status": "ok"} for b in mine],
                "events": events}
        (inp / "feeds" / (s["source_id"] + ".json")).write_text(json.dumps(feed, indent=1, sort_keys=True, ensure_ascii=False) + "\n", "utf-8")
        src_map[s["source_id"]] = {"name": s["name"], "bulletins": [b["bulletin_id"] for b in mine]}
    projection = {"scenario_manifest_hash": sc.manifest_hash, "sources": src_map, "evidence": evidence, "assumed_kind": ASSUMED_KIND,
                  "freshness_minutes": WINDOW_MINUTES,
                  "input_files": {str(p.relative_to(rd)): lib.file_sha256(p) for p in sorted(inp.rglob("*")) if p.is_file()}}
    (rd / "projection.json").write_text(json.dumps(projection, indent=1, sort_keys=True) + "\n")
    # verify with the real component that the projected registry and feeds load (a cutoff before any bulletin: no claims)
    probe = _native_brief(lib.format_utc(min(lib.parse_utc(b["published_at"]) for b in bulletins) - datetime.timedelta(seconds=1)), [])
    if probe["counts"]["claims"] != 0 or probe["counts"]["sources_expected"] != len(sources):
        raise AdapterError("NATIVE_ERROR", "projected feeds did not load as expected", probe["counts"])
    return projection


def _projection() -> dict:
    f = lib.run_dir(NAME) / "projection.json"
    if not f.exists():
        raise AdapterError("UNAVAILABLE", "scenario not projected yet (run the `project` op)")
    return json.loads(f.read_text("utf-8"))


def _native_brief(as_of: str, watch: list) -> dict:
    if not _py().exists():
        raise AdapterError("NOT_BUILT", "component environment missing (run the `build` op)")
    rd = lib.run_dir(NAME)
    (rd / "work").mkdir(exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="brief-", dir=str(rd / "work")))
    try:
        # A fresh store per call: editions are immutable and cached by run key inside a store.
        cmd = [_py(), "-m", "market_intelligence", "--config", _input() / "sources.json", "--feeds", _input() / "feeds", "--db", tmp / "briefs.sqlite3",
               "brief", "--as-of", as_of, "--format", "json"]
        for w in watch:
            cmd.append("--watch=" + w)
        cp = lib.run(cmd, env=_env(), cwd=tmp, timeout=60, check=False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if cp.returncode != 0:
        err = {}
        for line in reversed(cp.stderr.decode("utf-8", "replace").splitlines()):
            try:
                cand = json.loads(line)
            except ValueError:
                continue
            if isinstance(cand, dict) and cand.get("outcome") == "failed":
                err = cand
                break
        raise AdapterError(NATIVE_CODES.get(err.get("code"), "NATIVE_ERROR"), "brief failed natively: %s (%s)" % (err.get("code"), err.get("field")),
                           {"native_code": err.get("code"), "field": err.get("field"), "exit_status": cp.returncode,
                            "stderr": None if err else cp.stderr.decode("utf-8", "replace")[-600:]})
    try:
        brief_doc = json.loads(cp.stdout.decode("utf-8"), parse_float=decimal.Decimal)
    except ValueError:
        raise AdapterError("NATIVE_ERROR", "brief printed non-JSON output", {"stdout": cp.stdout.decode("utf-8", "replace")[:400]})
    if brief_doc.get("schema_version") != 1 or brief_doc.get("mode") != "fixture":
        raise AdapterError("CONTRACT_MISMATCH", "unexpected native brief schema_version/mode: %r/%r" % (brief_doc.get("schema_version"), brief_doc.get("mode")))
    return brief_doc


def _utc(ts: str) -> str:
    return lib.format_utc(datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=datetime.timezone.utc))


def _dec(v):
    return None if v is None else format(v.normalize() if isinstance(v, decimal.Decimal) else decimal.Decimal(str(v)), "f")


def brief(req: dict) -> dict:
    extra = sorted(set(req) - {"as_of", "watch"})
    if extra:
        raise AdapterError("INVALID_INPUT", "unsupported request field(s): %s" % ", ".join(extra))
    if not isinstance(req.get("as_of"), str):
        raise AdapterError("INVALID_INPUT", "as_of (UTC, ending in Z) is required; the adapter never defaults to the wall clock")
    as_of = lib.format_utc(lib.parse_utc(req["as_of"]))
    watch = req.get("watch") or []
    if not isinstance(watch, list) or not all(isinstance(w, str) and w for w in watch):
        raise AdapterError("INVALID_INPUT", "watch must be a list of instrument tokens")
    proj = _projection()
    native = _native_brief(as_of, watch)
    if _utc(native["as_of"]) != as_of:
        raise AdapterError("CONTRACT_MISMATCH", "native brief was built for a different cutoff", {"as_of": native.get("as_of")})
    cutoff = lib.parse_utc(as_of)
    claims = []
    for c in native.get("claims") or []:
        if c.get("kind") not in CLASSIFICATION or not c.get("citations"):
            raise AdapterError("CONTRACT_MISMATCH", "unexpected native claim kind or missing citation", {"kind": c.get("kind")})
        cit = c["citations"][0]
        m = proj["evidence"].get(cit.get("evidence_id"))
        if m is None or m["native_version_id"] != cit.get("version_id") or m["passage_sha256"] != cit.get("hash"):
            raise AdapterError("CONTRACT_MISMATCH", "native citation %r is not a projected bulletin (or its hash differs)" % cit.get("evidence_id"))
        published = _utc(cit["published_at"])
        if published != m["published_at"] or lib.parse_utc(published) > cutoff or lib.parse_utc(_utc(cit["available_at"])) > cutoff:
            raise AdapterError("CONTRACT_MISMATCH", "native citation %s violates the as-of cutoff" % cit.get("evidence_id"))
        if c.get("text") != cit.get("quote"):
            raise AdapterError("CONTRACT_MISMATCH", "native claim text is not the verbatim quote of its primary citation")
        claims.append({"claim": cit["title"], "classification": CLASSIFICATION[c["kind"]], "evidence_id": cit["evidence_id"],
                       "published_at": published, "source_passage": cit["quote"], "source_revision": cit["evidence_id"] + "@%d" % cit["revision"]})
    cov = native.get("coverage") or {}
    status_by_source = {s["source_id"]: s for s in cov.get("sources") or []}
    warnings = []
    for w in cov.get("warnings") or []:
        sid = w.get("source_id")
        if sid not in proj["sources"]:
            raise AdapterError("CONTRACT_MISMATCH", "native coverage names an unknown source %r" % sid)
        st = status_by_source.get(sid) or {}
        last = _utc(st["last_check_at"]) if st.get("last_check_at") else None
        detail = ("last publication seen at %s, older than the %d minute window" % (last, proj["freshness_minutes"]) if last
                  else "no publication from this source at or before as_of")
        warnings.append("coverage %s: %s (%s): %s" % (w.get("code"), proj["sources"][sid]["name"], sid, detail))
    counts = native.get("counts") or {}
    if counts.get("omitted_stories"):
        warnings.append("coverage omitted_stories: %d stories beyond the native limit of 12 claims were left out" % counts["omitted_stories"])
    unsupported = ["watch:%s (no instrument tags in the scenario bulletins; the component has no symbol resolution)" % w for w in native.get("watchlist") or []]
    assumptions = ["Look-back window is %s to %s (24 hours, fixed by the component)." % (_utc(native["window_start"]), as_of),
                   "A bulletin is visible only if it was published at or before as_of.",
                   "Source liveness is inferred from publication times: the scenario has no source health probes."]
    if any(not m["kind_from_scenario"] for m in proj["evidence"].values()):
        assumptions.append("Scenario bulletins carry no fact/opinion label; they are projected as %s, as reported by the named source." % proj["assumed_kind"])
    artifact = {"schema_version": "platform.research_artifact/v1", "artifact_id": "ra_" + native["run_key"], "mode": lib.mode(), "kind": "market_brief",
                "subject": "market" if not native.get("watchlist") else "watch:" + ",".join(native["watchlist"]), "as_of": as_of, "claims": claims,
                "assumptions": assumptions, "unsupported_fields": unsupported, "warnings": warnings,
                "run_manifest": {"component": NAME, "component_revision": lib.tree_revision(NAME), "native_schema": "market_intelligence brief schema_version 1",
                                 "input_hash": canon.hash_value({"request": req, "inputs": proj["input_files"]}),
                                 "output_hash": "sha256:" + hashlib.sha256(json.dumps(native, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()},
                "data_rights": lib.Scenario().manifest["data_rights"]}
    lib.validate("platform.research_artifact/v1", artifact)
    result = {"artifact": artifact,
              "native": {"run_key": native["run_key"], "snapshot_id": native.get("snapshot_id"), "edition_date": native.get("edition_date"),
                         "status": native.get("status"), "window_start": _utc(native["window_start"]),
                         "claims": [{"evidence_id": c["citations"][0]["evidence_id"], "kind": c["kind"], "category": c.get("category"),
                                     "confidence": _dec(c.get("confidence")), "source_id": c["citations"][0]["source_id"],
                                     "source_name": c["citations"][0].get("source_name"), "event_time": _utc(c["event_time"]),
                                     "citations": len(c["citations"])} for c in native.get("claims") or []],
                         "coverage": [{"source_id": s["source_id"], "status": s.get("status"),
                                       "last_check_at": _utc(s["last_check_at"]) if s.get("last_check_at") else None,
                                       "age_seconds": _dec(s.get("age_seconds"))} for s in cov.get("sources") or []],
                         "counts": {k: v for k, v in counts.items()}}}
    return {"result": result,
            "manifest": {"component": NAME, "data_manifest_hash": canon.hash_value(proj["input_files"]), "seed": None,
                         "native_schema": "market_intelligence brief schema_version 1", "result_hash": canon.hash_value(result),
                         "temporal_splits": [{"name": "look_back_window", "start": _utc(native["window_start"]), "end": as_of}],
                         "wall_clock_fields_excluded": ["job.duration_ms (stderr job line)"]},
            "limitations": LIMITATIONS, "research_only": True}


def health(_req: dict) -> dict:
    proj = _projection()
    sc = lib.Scenario()
    native = _native_brief(sc.clock_start, [])
    ok = native["counts"]["sources_expected"] == len(proj["sources"]) and all(
        lib.file_sha256(lib.run_dir(NAME) / rel) == sha for rel, sha in proj["input_files"].items())
    return {"status": "ok" if ok else "degraded",
            "native": {"probe_as_of": sc.clock_start, "brief_status": native.get("status"), "counts": native["counts"], "mode": native.get("mode")}}


def capabilities(_req: dict) -> dict:
    return {"reads": ["brief"], "writes": [],
            "native": {"claim_kinds": sorted(CLASSIFICATION), "categories": ["macro", "sector", "earnings", "corporate-actions", "unknown"],
                       "coverage_warning_codes": ["source_unavailable", "stale_input"], "look_back_minutes": WINDOW_MINUTES, "max_claims": 12,
                       "contradiction_detection": False, "symbol_resolution": False, "language_model": None}}


def selftest(_req: dict) -> dict:
    r = brief({"as_of": lib.Scenario().clock_start})
    return {"artifact_id": r["result"]["artifact"]["artifact_id"], "claims": len(r["result"]["artifact"]["claims"]),
            "result_hash": r["manifest"]["result_hash"]}


if __name__ == "__main__":
    lib.main(NAME, {"build": build, "project": project, "health": health, "capabilities": capabilities, "selftest": selftest, "brief": brief},
             NATIVE, "adapter.market-intelligence-agent/v1")
