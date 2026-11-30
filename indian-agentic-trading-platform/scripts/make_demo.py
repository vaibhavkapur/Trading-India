#!/usr/bin/env python3
"""Assemble the frames captured by `scripts/ui_e2e.py --frames` into one animated PNG (docs/screenshots/demo.png) and a
captioned walkthrough (docs/demo.md with the individual frames under docs/screenshots/).

Standard library only: an animated PNG is the original PNG frames re-wrapped (acTL/fcTL/fdAT chunks); no pixel is
re-encoded and no encoder is needed. Every frame is a real screen of the workstation on the synthetic fixture stack,
taken while the browser test suite was driving it.
"""
from __future__ import annotations

import pathlib
import shutil
import struct
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
FRAMES = ROOT / ".run" / "ui-frames"
SIG = b"\x89PNG\r\n\x1a\n"
SECONDS_PER_FRAME = 3

CAPTIONS = {
    "overview": ("Overview", "Mode, scenario clock, kill switch, ledger imbalance and the 30 components with their evidence-derived status. The clock moves only when asked."),
    "market-watch": ("Market watch", "Quotes per broker source with age and quality; a missing side stays missing."),
    "portfolio-risk": ("Multi-broker portfolio and consolidated risk", "Broker-read snapshots and the paper book are separate namespaces; consolidated risk states which accounts it could not cover."),
    "agent-clarification": ("Agent: clarification", "FIXCO is listed on two venues, so the planner asks instead of choosing."),
    "agent-draft-with-evidence": ("Agent: cited research and a typed draft", "Filing evidence with source revision and publication time, and a draft that is neither a proposal nor an order. The agent has no write tools."),
    "ticket-preview": ("Approval ticket: deterministic preview", "Exact terms, terms hash, fee estimate and every check with its evidence reference."),
    "ticket-approved": ("Approval ticket: approved", "The owner approved these exact terms; the single-use approval has an expiry. Nothing is dispatched yet."),
    "order-filled": ("Simulated order filled", "Fills come from the paper matcher as the scenario clock advances. They are not exchange executions."),
    "ticket-rejected": ("A rejected preview", "A proposal that fails a check lists its reasons and cannot be approved."),
    "order-cancelled-replace-form": ("Amendment is cancel-and-replace", "A working order is never modified in place. Once it is closed, new terms can be proposed for the remainder."),
    "replacement-needs-approval": ("The replacement needs its own approval", "New terms, new terms hash, new approval. The old approval is useless for it."),
    "research-tick-replay": ("Quant research: allowlisted job", "A bounded tick replay with injected faults, stored as a research-only result with a manifest."),
    "reconciliation-break": ("Post-trade reconciliation", "A synthetic contract note with one charge changed by 3 paise produces a recorded break, not a silent correction."),
    "kill-switch-active": ("Kill switch", "While active, no new proposal can be approved or dispatched; working orders are not silently cancelled."),
    "connections": ("Connections", "Four synthetic broker accounts with their grants and capabilities."),
    "order-outcome-unknown": ("Uncertain acknowledgement", "With the matcher stopped the order is UNKNOWN: reservation kept, no fill invented, no blind resend. It is resolved from the matcher's evidence when it returns."),
}


def chunks(data: bytes):
    assert data[:8] == SIG, "not a PNG"
    i = 8
    while i < len(data):
        n, kind = struct.unpack(">I4s", data[i:i + 8])
        yield kind, data[i + 8:i + 8 + n]
        i += 12 + n


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def main() -> int:
    frames = sorted(FRAMES.glob("*.png"))
    if not frames:
        sys.exit("no frames under %s: run `python3 scripts/ui_e2e.py --frames` first" % FRAMES)
    parsed = [list(chunks(f.read_bytes())) for f in frames]
    ihdr = parsed[0][0][1]
    for f, p in zip(frames, parsed):
        if p[0][1] != ihdr:
            sys.exit("%s has a different size or pixel format; all frames must match" % f.name)
    width, height = struct.unpack(">II", ihdr[:8])
    out = [SIG, chunk(b"IHDR", ihdr), chunk(b"acTL", struct.pack(">II", len(frames), 0))]
    seq = 0
    for n, p in enumerate(parsed):
        out.append(chunk(b"fcTL", struct.pack(">IIIIIHHBB", seq, width, height, 0, 0, SECONDS_PER_FRAME, 1, 0, 0)))
        seq += 1
        for kind, body in p:
            if kind != b"IDAT":
                continue
            if n == 0:
                out.append(chunk(b"IDAT", body))
            else:
                out.append(chunk(b"fdAT", struct.pack(">I", seq) + body))
                seq += 1
    out.append(chunk(b"IEND", b""))
    img = ROOT / "docs" / "screenshots"
    img.mkdir(parents=True, exist_ok=True)
    (img / "demo.png").write_bytes(b"".join(out))
    stills = img
    for old_frame in img.glob("[0-9][0-9]-*.png"):
        old_frame.unlink()
    md = ["# Demonstration guide", "",
          "Three terminal walkthroughs run on the real stack: `make demo` (cash-equity workflow), `make demo-faults` (duplicate submit, matcher outage, restart, kill switch) and `make demo-research` (portfolio, research, quant and options jobs). The screens below show the same workflows in the workstation.", "",
          "Recorded from the real fixture stack while the browser test suite (`make ui-e2e`) was driving the workstation in Chrome. "
          "Every screen shows synthetic data; no broker, exchange or language model was contacted and no live order exists.", "",
          "The same frames play as one animation in [screenshots/demo.png](screenshots/demo.png) (animated PNG, %d frames, %d s each). "
          "It is a sequence of real screens, not a screen video: transitions between screens are not captured." % (len(frames), SECONDS_PER_FRAME), "",
          "Regenerate: `python3 scripts/ui_e2e.py --frames && python3 scripts/make_demo.py`.", ""]
    for i, f in enumerate(frames, 1):
        key = f.stem.split("-", 1)[1]
        title, caption = CAPTIONS.get(key, (key.replace("-", " ").capitalize(), ""))
        shutil.copy(f, stills / f.name)
        md += ["## %d. %s" % (i, title), "", caption, "", "![%s](screenshots/%s)" % (title, f.name), ""]
    (ROOT / "docs" / "demo.md").write_text("\n".join(md), "utf-8")
    size = (img / "demo.png").stat().st_size
    print("demo: %d frames, %dx%d, %.1f MB -> docs/screenshots/demo.png and docs/demo.md" % (len(frames), width, height, size / 1e6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
