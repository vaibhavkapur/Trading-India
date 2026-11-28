"""Map a local RSS 2.0 channel and its fixture observation metadata to the v1 feed."""

from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

from .domain import BriefError, digest, require, string, token

NAMESPACE = "urn:market-intelligence:fixture:v1"
NS = "{" + NAMESPACE + "}"


def decode(data):
    try:
        xml = data.decode("utf-8")
        require("<!DOCTYPE" not in xml and "<!ENTITY" not in xml and "\0" not in xml, "rss_declaration")
        root = ET.fromstring(xml)  # noqa: S314 - bounded UTF-8; DTDs and entities rejected above.
    except (UnicodeError, ET.ParseError, ValueError):
        raise BriefError("invalid_input", "rss_xml") from None
    require(root.tag == "rss" and root.get("version") == "2.0", "rss_version", "missing_capability")
    channel = root.find("channel")
    require(channel is not None, "rss_channel")
    require(channel.get(NS + "version") == "1", "schema_version")
    sid = token(channel.get(NS + "source"), "source_id")
    checks = [dict(check.attrib) for check in channel.findall(NS + "check")]
    events = []
    for item in channel.findall("item"):
        guid = token(item.findtext("guid"), "rss_guid")
        quote = string(item.findtext("description"), "rss_description", 600)
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "").isoformat()
        except (TypeError, ValueError, OverflowError):
            raise BriefError("invalid_input", "rss_pub_date") from None
        events.append(
            {
                "schema_version": 1,
                "kind": item.findtext(NS + "kind"),
                "event_time": item.findtext(NS + "eventTime", published),
                "observed_at": item.findtext(NS + "observedAt"),
                "ingested_at": item.findtext(NS + "ingestedAt"),
                "embargo_until": item.findtext(NS + "embargoUntil"),
                "scheduled_for": item.findtext(NS + "scheduledFor"),
                "origin_story": item.findtext(NS + "originStory"),
                "tags": [c.text for c in item.findall("category")],
                "instruments": [c.text for c in item.findall(NS + "instrument")],
                "evidence": {
                    "schema_version": 1,
                    "kind": "passage",
                    "evidence_id": "ev-" + guid,
                    "document_id": guid,
                    "version_id": guid + "@1",
                    "revision": 1,
                    "source_id": sid,
                    "source_url": item.findtext("link"),
                    "title": item.findtext("title"),
                    "published_at": published,
                    "hash": "sha256:" + digest(quote),
                    "start": 0,
                    "end": len(quote),
                    "quote": quote,
                    "locator": None,
                },
            }
        )
    return {"schema_version": 1, "source_id": sid, "checks": checks, "events": events}
