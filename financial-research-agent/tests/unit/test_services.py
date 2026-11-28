"""Ranking, point-in-time selection, configuration, instrument resolution and log redaction."""

import json
import logging
from datetime import date, datetime, timedelta, timezone

import pytest

from research_agent.adapters.embedding import HashingEmbedder, cosine
from research_agent.adapters.instrument_master import FixtureInstrumentMaster
from research_agent.config import PROJECT_ROOT, load_settings
from research_agent.domain.errors import HTTP_STATUS, ErrorCode, ResearchError
from research_agent.services.point_in_time import select_versions
from research_agent.services.ranking import bm25, ranked, reciprocal_rank_fusion, tokenize
from research_agent.services.telemetry import JsonFormatter, redact, set_correlation_id

from .helpers import PUBLISHED, document

# --- ranking -----------------------------------------------------------------------------------


def test_tokenize_lowercases_and_drops_stopwords() -> None:
    assert tokenize("The Profit-before tax of FY2024-25!") == ["profit", "before", "tax", "fy2024", "25"]


def test_bm25_ranks_the_matching_document_first_and_ignores_non_matches() -> None:
    documents = {
        "a": tokenize("final dividend recommended per equity share"),
        "b": tokenize("capacity expansion at the forging plant"),
        "c": tokenize("dividend"),
    }
    scores = bm25(tokenize("dividend per share"), documents)
    assert "b" not in scores or scores["b"] == 0
    assert ranked({k: v for k, v in scores.items() if v > 0}, 5)[0] == "a"
    assert bm25(tokenize("nothing matches"), documents) == {} or not any(
        bm25(tokenize("zzz"), documents).values()
    )


def test_ranking_is_independent_of_insertion_order() -> None:
    assert ranked({"b": 1.0, "a": 1.0, "c": 2.0}, 3) == ["c", "a", "b"]
    assert ranked({"a": 1.0, "c": 2.0, "b": 1.0}, 2) == ["c", "a"]


def test_reciprocal_rank_fusion_rewards_agreement() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]])
    assert ranked(fused, 4)[:2] == ["a", "b"]
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["d"] < fused["a"]


def test_hashing_embedder_is_deterministic_and_normalised() -> None:
    embedder = HashingEmbedder()
    first, second = embedder.embed("Dividend per equity share"), embedder.embed("dividend per equity share!")
    assert first == second
    assert len(first) == 256
    assert cosine(first, first) == pytest.approx(1.0)
    assert cosine(first, embedder.embed("dividends per share")) > cosine(
        first, embedder.embed("forging capacity")
    )
    assert embedder.embed("") == [0.0] * 256


# --- point in time -----------------------------------------------------------------------------


def revisions():
    first = document(version_id="doc@1", document_id="doc", revision=1, published_at=PUBLISHED)
    second = document(
        version_id="doc@2",
        document_id="doc",
        revision=2,
        supersedes="doc@1",
        published_at=PUBLISHED + timedelta(days=20),
    )
    return first, second


def test_a_revision_is_invisible_until_the_instant_it_is_published() -> None:
    first, second = revisions()
    before = select_versions([first, second], second.published_at - timedelta(microseconds=1))
    assert before.current_ids == ["doc@1"]
    assert before.superseded == {}
    at = select_versions([first, second], second.published_at)
    assert at.current_ids == ["doc@2"]
    assert [d.version_id for d in at.superseded["doc"]] == ["doc@1"]
    assert select_versions([first, second], first.published_at - timedelta(seconds=1)).current == []


def test_an_unreadable_newer_revision_is_surfaced_and_the_older_one_is_not_silently_final() -> None:
    first, second = revisions()
    blocked = second.model_copy(update={"status": "inaccessible", "hash": None, "access_reason": "http_403"})
    selection = select_versions([first, blocked], blocked.published_at)
    assert selection.current_ids == ["doc@1"]
    assert [d.version_id for d in selection.inaccessible] == ["doc@2"]


def test_selection_does_not_depend_on_input_order() -> None:
    first, second = revisions()
    as_of = second.published_at
    assert (
        select_versions([second, first], as_of).current_ids
        == select_versions([first, second], as_of).current_ids
    )


# --- configuration -----------------------------------------------------------------------------


def test_default_mode_is_fixture_and_paths_stay_inside_the_project() -> None:
    settings = load_settings({})
    assert settings.mode == "fixture"
    assert settings.host == "127.0.0.1"
    assert settings.db_path == PROJECT_ROOT / ".state" / "research.sqlite"


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_modes_this_project_does_not_implement_fail_closed(mode: str) -> None:
    with pytest.raises(ResearchError) as caught:
        load_settings({"TRADING_MODE": mode})
    assert caught.value.code is ErrorCode.UNSUPPORTED_CAPABILITY


@pytest.mark.parametrize(
    ("env", "code"),
    [
        ({"TRADING_MODE": "live"}, ErrorCode.INVALID_INPUT),
        ({"TRADING_MODE": "FIXTURE"}, ErrorCode.INVALID_INPUT),
        ({"FRA_HOST": "0.0.0.0"}, ErrorCode.PERMISSION_DENIED),  # noqa: S104
        ({"FRA_HOST": "192.168.1.10"}, ErrorCode.PERMISSION_DENIED),
        ({"FRA_PORT": "http"}, ErrorCode.INVALID_INPUT),
        ({"FRA_PORT": "80"}, ErrorCode.INVALID_INPUT),
        ({"FRA_STALE_AFTER_DAYS": "0"}, ErrorCode.INVALID_INPUT),
        ({"FRA_LOG_LEVEL": "verbose"}, ErrorCode.INVALID_INPUT),
    ],
)
def test_invalid_configuration_is_rejected(env: dict, code: ErrorCode) -> None:
    with pytest.raises(ResearchError) as caught:
        load_settings(env)
    assert caught.value.code is code


def test_every_error_code_has_an_http_status() -> None:
    assert set(HTTP_STATUS) == set(ErrorCode)
    assert ResearchError(ErrorCode.NOT_FOUND, "x").to_dict() == {"code": "not_found", "message": "x"}


# --- instrument master contract ----------------------------------------------------------------


@pytest.fixture(scope="module")
def instruments() -> FixtureInstrumentMaster:
    return FixtureInstrumentMaster.load(
        PROJECT_ROOT / "fixtures" / "instrument_master" / "instruments.v1.json"
    )


@pytest.mark.parametrize(
    "identifier", ["NSE:ZENFIX", "nse:zenfix", "BSE:599001", "599001", "ZENFIX", "iss-zenfix"]
)
def test_identifiers_resolve_to_the_same_issuer(
    instruments: FixtureInstrumentMaster, identifier: str
) -> None:
    assert instruments.resolve(identifier, date(2025, 6, 30)).issuer_id == "iss-zenfix"


def test_isin_resolves(instruments: FixtureInstrumentMaster) -> None:
    isin = next(i.isin for i in instruments.resolve("NSE:ZENFIX", date(2025, 6, 30)).instruments if i.isin)
    assert isin.startswith("ZZ"), "synthetic ISINs must not look like real Indian ISINs"
    assert instruments.resolve(isin, date(2025, 6, 30)).issuer_id == "iss-zenfix"


def test_a_symbol_shared_by_two_issuers_is_ambiguous_not_guessed(
    instruments: FixtureInstrumentMaster,
) -> None:
    with pytest.raises(ResearchError) as caught:
        instruments.resolve("NILSAMP", date(2025, 6, 30))
    assert caught.value.code is ErrorCode.AMBIGUOUS_INSTRUMENT
    assert caught.value.details["candidates"] == ["BSE:NILSAMP", "NSE:NILSAMP"]
    assert instruments.resolve("NSE:NILSAMP", date(2025, 6, 30)).issuer_id == "iss-nilsamp"
    assert instruments.resolve("BSE:NILSAMP", date(2025, 6, 30)).issuer_id == "iss-nilsamp-traders"


def test_symbol_changes_are_effective_dated(instruments: FixtureInstrumentMaster) -> None:
    assert instruments.resolve("NSE:KAVSMPL", date(2024, 6, 30)).issuer_id == "iss-kavdemo"
    assert instruments.resolve("NSE:KAVDEMO", date(2024, 7, 1)).issuer_id == "iss-kavdemo"
    for identifier, on in (("NSE:KAVSMPL", date(2024, 7, 1)), ("NSE:KAVDEMO", date(2024, 6, 30))):
        with pytest.raises(ResearchError) as caught:
            instruments.resolve(identifier, on)
        assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.parametrize(
    "identifier", ["NOPE", "NSE:", ":ZENFIX", "NFO:ZENFIX", "INE000000000", "", "NSE:ZENFIX:EQ"]
)
def test_unknown_identifiers_are_not_found(instruments: FixtureInstrumentMaster, identifier: str) -> None:
    with pytest.raises(ResearchError) as caught:
        instruments.resolve(identifier, date(2025, 6, 30))
    assert caught.value.code in (ErrorCode.NOT_FOUND, ErrorCode.INVALID_INPUT)


# --- log redaction -----------------------------------------------------------------------------


def test_credential_like_fields_are_redacted_at_any_depth() -> None:
    cleaned = redact(
        {
            "issuer": "NSE:ZENFIX",
            "api_key": "abc",
            "Authorization": "Bearer abc",
            "nested": [{"access_token": "abc", "password": "abc", "path": "/v1/briefs"}],
        }
    )
    assert cleaned["issuer"] == "NSE:ZENFIX"
    assert cleaned["api_key"] == cleaned["Authorization"] == "[REDACTED]"
    assert cleaned["nested"][0] == {
        "access_token": "[REDACTED]",
        "password": "[REDACTED]",
        "path": "/v1/briefs",
    }
    assert "abc" not in json.dumps(cleaned)


def test_log_lines_are_json_with_a_correlation_id_and_utc_time() -> None:
    set_correlation_id("corr-1234")
    record = logging.LogRecord("research_agent", logging.INFO, __file__, 1, "ingest.completed", None, None)
    record.fields = {"ingested": 9, "client_secret": "abc"}
    entry = json.loads(JsonFormatter().format(record))
    assert entry["event"] == "ingest.completed"
    assert entry["correlation_id"] == "corr-1234"
    assert entry["ingested"] == 9
    assert entry["client_secret"] == "[REDACTED]"
    assert datetime.fromisoformat(entry["ts"].replace("Z", "+00:00")).tzinfo == timezone.utc
