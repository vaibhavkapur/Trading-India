# Assumptions and source checks

## Source register, 28 November 2026

The executable registry authorizes the locally generated material in this project. All names, quotations, financial figures, poll times and events in the feeds are synthetic. An absent BSE file deliberately models a missing source. The issuer, market desk and statistics office have no external connection. Live access, acquisition rights, retention, AI use, exchange session calendars and redistribution entitlements remain unverified. Broker tests are unverified. [Versioned source register](../config/sources.v1.json)

During implementation, the RBI press-release index and NSE announcements index were accessible as public reference pages. The BSE announcements URL returned HTTP 403 on the reference check. No feed adapter contacts these sites. [RBI releases](https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx) · [NSE announcements](https://www.nseindia.in/companies-listing/corporate-filings-announcements) · [BSE announcements](https://www.bseindia.com/corporates/ann.html)

## Reuse

The sibling financial research agent exposes a versioned Evidence model. The JSON adapter consumes its passage fields inside an event envelope. All nine generated passages were checked with that project's Evidence model. The fixture adapter restricts URLs to its registered local source and verifies UTF-8 text documents. Integration with a running research service would require a compatible source and access adapter. [Research model](../../financial-research-agent/src/research_agent/domain/models.py)

The local Trading-Agentic source archive contains the macro agent's embargo/as-of contract and tests, and the sentiment engine's availability and syndication contracts and tests. The archive contains no license file. The implementation uses its own code and fixtures. [Macro foundation](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/macro-intelligence-agent) · [Sentiment foundation](https://github.com/vaibhavkapur/Trading-Agentic/tree/main/financial-sentiment-analysis-engine)

## Evaluation limits

The fixture runs at 17:00 IST on every calendar date. This is an editorial cutoff. It carries no exchange holiday or settlement semantics. Classification weights encode deterministic rule precedence. Trusted fixture annotations supply fact, opinion or unverified status and common-origin identifiers. The agent has no independent fact-checking service.

The two-day oracle expects eight distinct stories. Acceptance requires eight exact, correctly labeled quotations, eight temporally eligible headlines, eight distinct story IDs and both editions matching the expected primary evidence IDs and topics. The report includes median hours between first story availability and the scheduled cutoff. These checks measure fixture behavior. [Fixture oracle](../fixtures/oracle.v1.json)

The benchmark performs 25 first-edition publications against separate in-memory databases, reading the same nine records from five feeds with six sources registered. The fixed v1 workload has no random generator. Measured duration includes validation, retrieval, classification and edition insertion and excludes database initialization and commit. Compare medians under similar local conditions. The checked-in baseline records the Python, SQLite, OS and CPU architecture and the measured milliseconds. [Measured baseline](../examples/validation.json)
