from pathlib import Path

import pytest

from research_agent.config import PROJECT_ROOT
from research_agent.domain.errors import ErrorCode, ResearchError
from research_agent.domain.models import SourceRegistry
from research_agent.services.registry import Registry

REGISTRY_PATH = PROJECT_ROOT / "config" / "source_registry.v1.json"
GOOD = "https://nse-filings.example/corporate/ZENFIX/results.html"


@pytest.fixture(scope="module")
def registry() -> Registry:
    return Registry.load(REGISTRY_PATH)


def test_allowlisted_fixture_source_is_authorised(registry: Registry) -> None:
    source = registry.authorize("fixture-nse-filings", GOOD, "financial_results", "fixture")
    assert source.source_id == "fixture-nse-filings"
    assert source.access == "fixture"


@pytest.mark.parametrize(
    "url",
    [
        "http://nse-filings.example/corporate/x.html",  # not https
        "https://nse-filings.example.evil.test/corporate/x.html",  # lookalike host
        "https://evil.test/nse-filings.example/corporate/x.html",  # allowlisted name in the path
        "https://nse-filings.example@evil.test/corporate/x.html",  # userinfo trick
        "https://user:secret@nse-filings.example/corporate/x.html",  # fake credentials. security-scan: ignore
        "https://nse-filings.example:8443/corporate/x.html",  # explicit port
        "https://NSE-FILINGS.example/corporate/x.html",  # host case games
        "https://nse-filings.example./corporate/x.html",  # trailing-dot host
        "https://nse-filings.example/corporate/../private/x.html",  # traversal
        "https://nse-filings.example/corporate/%2e%2e/private/x.html",  # encoded traversal
        "https://nse-filings.example/corporate/%252e%252e/x.html",  # double encoding
        "https://nse-filings.example/corporate//x.html",  # empty path segment
        "https://nse-filings.example/corporatex/x.html",  # prefix without the separator
        "https://nse-filings.example/other/x.html",  # outside the allowlisted path
        "https://nse-filings.example\\@evil.test/corporate/x.html",  # backslash confusion
        "https://nse-filings.example/corporate/x.html\n",  # control character
        "https://nsе-filings.example/corporate/x.html",  # Cyrillic homoglyph in the host
        "file:///etc/passwd",
        "//nse-filings.example/corporate/x.html",
        "",
    ],
)
def test_url_tricks_do_not_pass_the_allowlist(registry: Registry, url: str) -> None:
    with pytest.raises(ResearchError) as caught:
        registry.authorize("fixture-nse-filings", url, "financial_results", "fixture")
    assert caught.value.code is ErrorCode.SOURCE_NOT_ALLOWLISTED


def test_unknown_source_is_rejected(registry: Registry) -> None:
    with pytest.raises(ResearchError) as caught:
        registry.authorize("some-blog", GOOD, "financial_results", "fixture")
    assert caught.value.code is ErrorCode.SOURCE_NOT_ALLOWLISTED


def test_document_kind_must_be_allowlisted_for_the_source(registry: Registry) -> None:
    kinds = {s.source_id: s.document_kinds for s in registry.model.sources}
    assert "investor_presentation" not in kinds["fixture-nse-filings"]
    with pytest.raises(ResearchError) as caught:
        registry.authorize("fixture-nse-filings", GOOD, "investor_presentation", "fixture")
    assert caught.value.code is ErrorCode.SOURCE_NOT_ALLOWLISTED


@pytest.mark.parametrize(
    ("source_id", "url"),
    [
        (
            "nse-corporate-filings",
            "https://www.nseindia.com/companies-listing/corporate-filings-financial-results",
        ),
        ("bse-corporate-filings", "https://www.bseindia.com/corporates/ann.html"),
    ],
)
def test_real_exchange_sources_are_registered_but_disabled(
    registry: Registry, source_id: str, url: str
) -> None:
    source = next(s for s in registry.model.sources if s.source_id == source_id)
    assert source.access == "disabled"
    assert source.rights_verified is False
    with pytest.raises(ResearchError) as caught:
        registry.authorize(source_id, url, "financial_results", "fixture")
    assert caught.value.code is ErrorCode.PERMISSION_DENIED


def test_every_enabled_source_uses_a_reserved_example_domain(registry: Registry) -> None:
    for source in registry.model.sources:
        if source.access == "fixture":
            assert all(".example/" in prefix for prefix in source.url_prefixes), source.source_id


def _registry_with(prefix: str) -> SourceRegistry:
    return SourceRegistry.model_validate(
        {
            "schema_version": 1,
            "registry_version": "test",
            "sources": [
                {
                    "source_id": "src-one",
                    "name": "One",
                    "url_prefixes": [prefix],
                    "document_kinds": ["financial_results"],
                    "access": "fixture",
                    "rights_basis": "synthetic",
                    "rights_verified": True,
                }
            ],
        }
    )


@pytest.mark.parametrize(
    "prefix",
    [
        "https://a.example/docs",
        "http://a.example/docs/",
        "https://a.example/docs/?x=1",
        "https://A.example/docs/",
    ],
)
def test_registry_refuses_loose_prefixes(prefix: str) -> None:
    with pytest.raises(ResearchError) as caught:
        Registry(_registry_with(prefix))
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_registry_file_with_unsupported_schema_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "registry.json"
    path.write_text(
        REGISTRY_PATH.read_text(encoding="utf-8").replace('"schema_version": 1', '"schema_version": 2', 1)
    )
    with pytest.raises(ResearchError) as caught:
        Registry.load(path)
    assert caught.value.code is ErrorCode.UNSUPPORTED_SCHEMA_VERSION
