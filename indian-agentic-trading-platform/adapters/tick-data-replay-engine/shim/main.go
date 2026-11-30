// Command iatpshim is owned by the flagship adapter, NOT by tick-data-replay-engine.
//
// The stock `replay` CLI has no command that records custom ticks and its `run`
// command discards every delivered item. This shim is copied into a private copy
// of the component (cmd/iatpshim) at build time and calls the component's own
// packages, unchanged:
//
//	iatpshim record  writes a JSONL segment + manifest with storage.WriteJSONLSegment / BuildManifest
//	iatpshim stream  runs engine.Replay exactly as `replay run` does and prints each DeliveredItem
//
// It always uses the virtual clock at speed 0 and never opts in to private captures;
// there is no flag for either.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"trading-india/tick-data-replay-engine/internal/checkpoint"
	"trading-india/tick-data-replay-engine/internal/clock"
	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/engine"
	"trading-india/tick-data-replay-engine/internal/fault"
	"trading-india/tick-data-replay-engine/internal/storage"
)

func die(err error) {
	if err != nil {
		fmt.Fprintf(os.Stderr, "error [%s]: %s\n", domain.CodeOf(err), domain.Redact(err.Error()))
		os.Exit(1)
	}
}

func record(args []string) {
	fs := flag.NewFlagSet("record", flag.ExitOnError)
	in := fs.String("events", "", "JSONL of unsealed trec.event/v1 records (no id, no hashes)")
	out := fs.String("out", "", "output directory")
	manifestID := fs.String("manifest-id", "", "manifest id")
	recordingID := fs.String("recording-id", "", "recording id")
	createdAt := fs.String("created-at", "", "manifest created_at (RFC 3339)")
	_ = fs.Parse(args)
	f, err := os.Open(*in)
	if err != nil {
		die(domain.WrapError(domain.ErrSourceUnavailable, "failed to read events", err))
	}
	defer f.Close()
	var events []domain.RecordedEvent
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 0, 1<<20), 1<<24)
	for sc.Scan() {
		if len(sc.Bytes()) == 0 {
			continue
		}
		var ev domain.RecordedEvent
		if err := json.Unmarshal(sc.Bytes(), &ev); err != nil {
			die(domain.WrapError(domain.ErrInvalidInput, fmt.Sprintf("malformed event line %d", len(events)+1), err))
		}
		if ev.Gap != nil && ev.Gap.GapID == "" {
			ev.Gap.GapID = domain.ComputeGapID(ev.Gap.Source, ev.Gap.Instrument, ev.Gap.Reason, ev.Ordinal, ev.Gap.GapStartTS, ev.Gap.GapEndTS)
		}
		events = append(events, ev)
	}
	die(sc.Err())
	if len(events) == 0 {
		die(domain.NewError(domain.ErrInvalidInput, "no events to record"))
	}
	created, err := time.Parse(time.RFC3339Nano, *createdAt)
	if err != nil {
		die(domain.WrapError(domain.ErrInvalidInput, "bad created-at", err))
	}
	ref, sealed, err := storage.WriteJSONLSegment(filepath.Join(*out, "segment-001.jsonl"), "seg-001", events, storage.SegmentWriterOptions{})
	die(err)
	m, err := storage.BuildManifest(*manifestID, *recordingID, events[0].EffectiveDate, domain.ModeFixture, events[0].Provenance,
		domain.SchemaJSONLFormat, created, []domain.SegmentRef{ref}, sealed, false)
	die(err)
	die(storage.WriteManifest(filepath.Join(*out, "manifest.json"), m, false))
	die(json.NewEncoder(os.Stdout).Encode(m))
}

func stream(args []string) {
	fs := flag.NewFlagSet("stream", flag.ExitOnError)
	manifestPath := fs.String("manifest", "", "manifest path")
	axis := fs.String("axis", string(domain.AxisEventTime), "event_ts|receive_ts")
	gap := fs.Int64("time-gap-ms", 5000, "time gap threshold in milliseconds (0 disables)")
	pause := fs.Uint64("pause-after", 0, "pause after N source events")
	resume := fs.String("resume", "", "cursor to resume from")
	faults := fs.String("faults", "", "fault plan")
	_ = fs.Parse(args)
	m, evs, err := storage.LoadAllSegments(*manifestPath, false)
	die(err)
	cfg := engine.Config{Mode: domain.ModeFixture, Axis: domain.TimeAxis(*axis), SpeedFactor: 0,
		TimeGapThreshold: time.Duration(*gap) * time.Millisecond, PauseAfterSource: *pause,
		Clock: clock.NewVirtualClock(time.Time{})}
	if *resume != "" {
		c, err := checkpoint.Load(*resume, &m)
		die(err)
		cfg.ResumeCursor = &c
	}
	if *faults != "" {
		p, err := fault.LoadPlan(*faults)
		die(err)
		cfg.FaultPlan = &p
	}
	w := bufio.NewWriterSize(os.Stdout, 1<<20)
	enc := json.NewEncoder(w)
	res, err := engine.Replay(context.Background(), m, evs, cfg, engine.ConsumerFunc(func(_ context.Context, it domain.DeliveredItem) error {
		return enc.Encode(map[string]any{"item": it})
	}))
	die(err)
	die(enc.Encode(map[string]any{"result": res}))
	die(w.Flush())
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: iatpshim record|stream [flags]")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "record":
		record(os.Args[2:])
	case "stream":
		stream(os.Args[2:])
	default:
		fmt.Fprintf(os.Stderr, "unknown subcommand %q\n", os.Args[1])
		os.Exit(2)
	}
}
