// Package engine implements the deterministic tick-data replay scheduler with
// event/arrival time axes, speed control, gap propagation, deduplication,
// deterministic tie breaks, checkpoints, and fault injection.
package engine

import (
	"context"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	"trading-india/tick-data-replay-engine/internal/checkpoint"
	"trading-india/tick-data-replay-engine/internal/clock"
	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/fault"
	"trading-india/tick-data-replay-engine/internal/obs"
)

// Consumer receives deterministically ordered events and gap markers.
type Consumer interface {
	OnItem(ctx context.Context, item domain.DeliveredItem) error
}

// ConsumerFunc adapts a function to Consumer.
type ConsumerFunc func(ctx context.Context, item domain.DeliveredItem) error

func (f ConsumerFunc) OnItem(ctx context.Context, item domain.DeliveredItem) error {
	return f(ctx, item)
}

// Config controls a single replay execution.
type Config struct {
	RunID             string
	CorrelationID     string
	Mode              domain.ExecutionMode
	Axis              domain.TimeAxis
	SpeedFactor       float64       // 0 = max speed (no sleep), 1.0 = 1x, 10.0 = 10x, etc.
	TimeGapThreshold  time.Duration // 0 disables time-gap synthesis; >0 emits GapMarker on delta > threshold
	StaleLagThreshold time.Duration // 0 disables stale flagging; >0 increments StaleEventsFlagged when receive_ts - event_ts > threshold
	QueueCapacity     int           // bounded consumer buffer capacity (default 1024)
	PauseAfterSource  uint64        // if > 0, cleanly pauses after processing this many source events in this invocation
	CheckpointPath    string        // optional path to persist ReplayCursor on pause/completion/interval
	CheckpointEvery   uint64        // persist checkpoint every N source events (0 = only on pause/end)
	ResumeCursor      *domain.ReplayCursor
	FaultPlan         *fault.Plan
	Clock             clock.Clock
	Logger            *obs.Logger
	AllowPrivate      bool
}

// RunResult summarizes a completed or paused replay execution.
type RunResult struct {
	Metrics obs.RunMetrics      `json:"metrics"`
	Cursor  domain.ReplayCursor `json:"cursor"`
}

// CompareEvents defines the strict, deterministic total order over RecordedEvents
// for the chosen time axis, ensuring equal-timestamp ties are always stable regardless
// of input ordering.
func CompareEvents(a, b domain.RecordedEvent, axis domain.TimeAxis) int {
	ta, _ := a.EffectiveTimestamp(axis)
	tb, _ := b.EffectiveTimestamp(axis)
	if !ta.Equal(tb) {
		if ta.Before(tb) {
			return -1
		}
		return 1
	}

	// Tie-break 1: secondary timestamp axis.
	if axis == domain.AxisEventTime {
		if !a.ReceiveTS.Equal(b.ReceiveTS) {
			if a.ReceiveTS.Before(b.ReceiveTS) {
				return -1
			}
			return 1
		}
	} else {
		if a.EventTS != nil && b.EventTS == nil {
			return -1
		}
		if a.EventTS == nil && b.EventTS != nil {
			return 1
		}
		if a.EventTS != nil && b.EventTS != nil && !a.EventTS.Equal(*b.EventTS) {
			if a.EventTS.Before(*b.EventTS) {
				return -1
			}
			return 1
		}
	}

	// Tie-break 2: source (lexicographic).
	if a.Source != b.Source {
		return strings.Compare(a.Source, b.Source)
	}
	// Tie-break 3: canonical instrument ID (lexicographic).
	if a.Instrument != b.Instrument {
		return strings.Compare(a.Instrument, b.Instrument)
	}
	// Tie-break 4: source_seq (present before absent, ascending).
	if a.SourceSeq != nil && b.SourceSeq == nil {
		return -1
	}
	if a.SourceSeq == nil && b.SourceSeq != nil {
		return 1
	}
	if a.SourceSeq != nil && b.SourceSeq != nil && *a.SourceSeq != *b.SourceSeq {
		if *a.SourceSeq < *b.SourceSeq {
			return -1
		}
		return 1
	}
	// Tie-break 5: unique monotonic recording ordinal.
	if a.Ordinal != b.Ordinal {
		if a.Ordinal < b.Ordinal {
			return -1
		}
		return 1
	}
	// Tie-break 6: event ID (final determinism safeguard across merged segments).
	return strings.Compare(a.ID, b.ID)
}

// SortCanonical returns a deterministically ordered copy of events for the given axis.
func SortCanonical(events []domain.RecordedEvent, axis domain.TimeAxis) []domain.RecordedEvent {
	out := make([]domain.RecordedEvent, len(events))
	copy(out, events)
	sort.Slice(out, func(i, j int) bool {
		return CompareEvents(out[i], out[j], axis) < 0
	})
	return out
}

// dedupKey computes the deterministic deduplication identity for a RecordedEvent.
func dedupKey(ev domain.RecordedEvent) string {
	if ev.Kind == domain.KindGapMarker && ev.Gap != nil {
		return "gap|" + ev.Gap.GapID
	}
	if ev.SourceSeq != nil {
		return fmt.Sprintf("seq|%s|%s|%d", ev.Source, ev.Instrument, *ev.SourceSeq)
	}
	ets := "nil"
	if ev.EventTS != nil {
		ets = strconv.FormatInt(ev.EventTS.UTC().UnixNano(), 10)
	}
	last := "nil"
	bid := "nil"
	ask := "nil"
	if ev.Payload != nil {
		if ev.Payload.LastPaise != nil {
			last = strconv.FormatInt(*ev.Payload.LastPaise, 10)
		}
		if ev.Payload.BidPaise != nil {
			bid = strconv.FormatInt(*ev.Payload.BidPaise, 10)
		}
		if ev.Payload.AskPaise != nil {
			ask = strconv.FormatInt(*ev.Payload.AskPaise, 10)
		}
	}
	return fmt.Sprintf("noseq|%s|%s|%s|%s|%d|%s|%s|%s",
		ev.Source, ev.Instrument, ev.Kind, ets, ev.ReceiveTS.UTC().UnixNano(), last, bid, ask)
}

// Replay executes a deterministic replay of manifest + events to consumer.
func Replay(ctx context.Context, manifest domain.ReplayManifest, rawEvents []domain.RecordedEvent, cfg Config, consumer Consumer) (RunResult, error) {
	if err := validateConfig(&cfg, manifest); err != nil {
		return RunResult{}, err
	}
	if consumer == nil {
		return RunResult{}, domain.NewError(domain.ErrInvalidInput, "consumer must not be nil")
	}

	wallStart := time.Now()
	ordered := SortCanonical(rawEvents, cfg.Axis)

	// Initialize or restore cursor state.
	var (
		startIdx          uint64
		deliverySeq       uint64
		deliveredEvents   uint64
		deliveredGaps     uint64
		skippedDuplicates uint64
		faultsInjected    uint64
		runningHash       = domain.GenesisHash
		lastOrd           uint64
		lastEventID       string
		lastAxisTS        *time.Time
		sourceSeqState    = map[string]uint64{}
		seenDedup         = map[string]struct{}{}
	)

	if cfg.ResumeCursor != nil {
		c := *cfg.ResumeCursor
		if err := c.Validate(); err != nil {
			return RunResult{}, err
		}
		if c.ManifestID != manifest.ManifestID || c.ManifestSHA256 != manifest.ManifestSHA256 {
			return RunResult{}, domain.NewError(domain.ErrChecksumMismatch, "resume cursor does not match manifest checksum")
		}
		if c.TimeAxis != cfg.Axis {
			return RunResult{}, domain.NewError(domain.ErrInvalidInput, "resume cursor time_axis differs from requested axis")
		}
		if c.NextScheduleIndex > uint64(len(ordered)) {
			return RunResult{}, domain.NewError(domain.ErrCorruptCheckpoint, "resume cursor index exceeds event count")
		}
		startIdx = c.NextScheduleIndex
		deliveredEvents = c.DeliveredEvents
		deliveredGaps = c.DeliveredGaps
		deliverySeq = deliveredEvents + deliveredGaps
		skippedDuplicates = c.SkippedDuplicates
		faultsInjected = c.FaultsInjected
		runningHash = c.RunningStreamSHA256
		lastOrd = c.LastDeliveredOrdinal
		lastEventID = c.LastDeliveredEventID
		if c.LastDeliveredTS != nil {
			lastAxisTS = domain.PtrTime(*c.LastDeliveredTS)
		}
		for k, v := range c.SourceSeqState {
			sourceSeqState[k] = v
		}
		for _, k := range c.SeenDedupKeys {
			seenDedup[k] = struct{}{}
		}
	}

	// Initialize clock if caller didn't inject one.
	clk := cfg.Clock
	if clk == nil {
		var initT time.Time
		if lastAxisTS != nil {
			initT = *lastAxisTS
		} else if len(ordered) > 0 {
			initT, _ = ordered[0].EffectiveTimestamp(cfg.Axis)
		} else {
			initT = manifest.CreatedAt.UTC()
		}
		clk = clock.NewVirtualClock(initT)
	} else if vc, ok := clk.(*clock.VirtualClock); ok {
		if lastAxisTS != nil {
			vc.Set(*lastAxisTS)
		} else if startIdx < uint64(len(ordered)) {
			t0, _ := ordered[startIdx].EffectiveTimestamp(cfg.Axis)
			vc.Set(t0)
		}
	}

	// Bounded delivery queue to enforce backpressure and cancellation safety.
	qCap := cfg.QueueCapacity
	if qCap <= 0 {
		qCap = 1024
	}
	queue := make(chan domain.DeliveredItem, qCap)
	errCh := make(chan error, 1)
	consumerCtx, cancelConsumer := context.WithCancel(ctx)
	defer cancelConsumer()

	go func() {
		defer close(errCh)
		for item := range queue {
			if err := consumer.OnItem(consumerCtx, item); err != nil {
				cancelConsumer()
				errCh <- err
				return
			}
		}
	}()

	metrics := obs.RunMetrics{
		CorrelationID:    cfg.CorrelationID,
		RunID:            cfg.RunID,
		ManifestID:       manifest.ManifestID,
		ExecutionMode:    cfg.Mode,
		TimeAxis:         cfg.Axis,
		SpeedFactor:      cfg.SpeedFactor,
		TotalInputEvents: uint64(len(ordered)),
		ErrorCounts:      map[string]uint64{},
		SourceCoverage:   map[string]obs.SourceCoverage{},
	}

	if cfg.Logger != nil {
		cfg.Logger.Info("replay_started", "starting deterministic replay", map[string]string{
			"run_id":       cfg.RunID,
			"manifest_id":  manifest.ManifestID,
			"time_axis":    string(cfg.Axis),
			"start_index":  strconv.FormatUint(startIdx, 10),
			"total_events": strconv.Itoa(len(ordered)),
		})
	}

	emit := func(item domain.DeliveredItem) error {
		deliverySeq++
		item.DeliverySeq = deliverySeq
		runningHash = domain.ChainStreamHash(runningHash, item)
		if item.Event != nil {
			deliveredEvents++
			lastOrd = item.Event.Ordinal
			lastEventID = item.Event.ID
			cov := metrics.SourceCoverage[item.Event.Source]
			cov.EventsDelivered++
			if item.UsedReceiveFallbk {
				cov.FallbackToRecvTS++
			}
			lagMS := item.Event.IngestTS.Sub(item.Event.ReceiveTS).Milliseconds()
			if lagMS > cov.MaxIngestLagMS {
				cov.MaxIngestLagMS = lagMS
			}
			metrics.SourceCoverage[item.Event.Source] = cov
		} else if item.Gap != nil {
			deliveredGaps++
			cov := metrics.SourceCoverage[item.Gap.Source]
			cov.GapsEmitted++
			metrics.SourceCoverage[item.Gap.Source] = cov
		}

		// Track queue watermark and push with cancellation support.
		if ql := len(queue) + 1; ql > metrics.QueueHighWatermark {
			metrics.QueueHighWatermark = ql
		}
		select {
		case queue <- item:
			return nil
		case <-consumerCtx.Done():
			return consumerCtx.Err()
		}
	}

	buildCursor := func(nextIdx uint64) domain.ReplayCursor {
		keys := make([]string, 0, len(seenDedup))
		for k := range seenDedup {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		seqCopy := make(map[string]uint64, len(sourceSeqState))
		for k, v := range sourceSeqState {
			seqCopy[k] = v
		}
		var lastTSCopy *time.Time
		if lastAxisTS != nil {
			lastTSCopy = domain.PtrTime(*lastAxisTS)
		}
		c := domain.ReplayCursor{
			SchemaVersion:        domain.SchemaCursorV1,
			CursorID:             fmt.Sprintf("cur_%s_%d", cfg.RunID, nextIdx),
			RunID:                cfg.RunID,
			ManifestID:           manifest.ManifestID,
			ManifestSHA256:       manifest.ManifestSHA256,
			TimeAxis:             cfg.Axis,
			SpeedFactor:          cfg.SpeedFactor,
			NextScheduleIndex:    nextIdx,
			LastDeliveredOrdinal: lastOrd,
			LastDeliveredEventID: lastEventID,
			LastDeliveredTS:      lastTSCopy,
			DeliveredEvents:      deliveredEvents,
			DeliveredGaps:        deliveredGaps,
			SkippedDuplicates:    skippedDuplicates,
			FaultsInjected:       faultsInjected,
			RunningStreamSHA256:  runningHash,
			SourceSeqState:       seqCopy,
			SeenDedupKeys:        keys,
			SavedAt:              clk.Now().UTC(),
		}
		if digest, err := domain.ComputeCursorSHA256(c); err == nil {
			c.CursorSHA256 = digest
		}
		return c
	}

	var (
		processedThisRun uint64
		nextIdx          = startIdx
		paused           bool
		runErr           error
	)

	for i := startIdx; i < uint64(len(ordered)); i++ {
		if err := ctx.Err(); err != nil {
			paused = true
			runErr = err
			break
		}
		if cfg.PauseAfterSource > 0 && processedThisRun >= cfg.PauseAfterSource {
			paused = true
			break
		}

		ev := ordered[i]
		evTS, usedFallback := ev.EffectiveTimestamp(cfg.Axis)

		// Track stale input lag when exchange timestamp is present.
		if cfg.StaleLagThreshold > 0 && ev.EventTS != nil {
			if ev.ReceiveTS.Sub(*ev.EventTS) > cfg.StaleLagThreshold {
				metrics.StaleEventsFlagged++
			}
		}

		// 1. Deduplication check.
		dk := dedupKey(ev)
		if _, exists := seenDedup[dk]; exists {
			skippedDuplicates++
			cov := metrics.SourceCoverage[ev.Source]
			cov.DuplicatesSkipped++
			metrics.SourceCoverage[ev.Source] = cov
			nextIdx = i + 1
			processedThisRun++
			continue
		}
		seenDedup[dk] = struct{}{}

		// 2. Advance clock according to speed factor before emitting items for this timestamp.
		if lastAxisTS != nil && evTS.After(*lastAxisTS) {
			delta := evTS.Sub(*lastAxisTS)
			// Time-gap detection (within the same effective date / session).
			if cfg.TimeGapThreshold > 0 && delta > cfg.TimeGapThreshold && ev.Kind != domain.KindGapMarker {
				gap := &domain.GapMarker{
					SchemaVersion:     domain.SchemaGapV1,
					GapID:             domain.ComputeGapID(ev.Source, ev.Instrument, domain.GapReasonTimeGap, ev.Ordinal, *lastAxisTS, evTS),
					Source:            ev.Source,
					Instrument:        ev.Instrument,
					Reason:            domain.GapReasonTimeGap,
					GapStartTS:        *lastAxisTS,
					GapEndTS:          evTS,
					DetectedAtOrdinal: ev.Ordinal,
					Details:           fmt.Sprintf("time gap of %dms exceeded threshold %dms", delta.Milliseconds(), cfg.TimeGapThreshold.Milliseconds()),
				}
				if err := emit(domain.DeliveredItem{
					ScheduledTS:    evTS,
					VirtualClockTS: clk.Now().UTC(),
					Gap:            gap,
				}); err != nil {
					paused = true
					runErr = err
					break
				}
			}

			if cfg.SpeedFactor > 0 {
				scaled := time.Duration(float64(delta) / cfg.SpeedFactor)
				if err := clk.Sleep(ctx, scaled); err != nil {
					paused = true
					runErr = err
					break
				}
			} else if vc, ok := clk.(*clock.VirtualClock); ok {
				vc.Set(evTS)
			}
		}

		// 3. Recorded GapMarker event propagates directly.
		if ev.Kind == domain.KindGapMarker && ev.Gap != nil {
			gapCopy := *ev.Gap
			if err := emit(domain.DeliveredItem{
				ScheduledTS:    evTS,
				VirtualClockTS: clk.Now().UTC(),
				Gap:            &gapCopy,
			}); err != nil {
				paused = true
				runErr = err
				break
			}
			lastAxisTS = domain.PtrTime(evTS)
			nextIdx = i + 1
			processedThisRun++
			if cfg.CheckpointPath != "" && cfg.CheckpointEvery > 0 && processedThisRun%cfg.CheckpointEvery == 0 {
				if _, err := checkpoint.Save(cfg.CheckpointPath, buildCursor(nextIdx)); err != nil {
					runErr = err
					break
				}
			}
			continue
		}

		// 4. Sequence-gap detection per (source, instrument).
		if ev.SourceSeq != nil {
			seqKey := ev.Source + "|" + ev.Instrument
			if prevSeq, ok := sourceSeqState[seqKey]; ok && *ev.SourceSeq > prevSeq+1 {
				exp := prevSeq + 1
				obsSeq := *ev.SourceSeq
				missing := obsSeq - exp
				startGap := evTS
				if lastAxisTS != nil && lastAxisTS.Before(evTS) {
					startGap = *lastAxisTS
				}
				gap := &domain.GapMarker{
					SchemaVersion:     domain.SchemaGapV1,
					GapID:             domain.ComputeGapID(ev.Source, ev.Instrument, domain.GapReasonSequenceGap, ev.Ordinal, startGap, evTS),
					Source:            ev.Source,
					Instrument:        ev.Instrument,
					Reason:            domain.GapReasonSequenceGap,
					ExpectedSeq:       &exp,
					ObservedSeq:       &obsSeq,
					MissingCount:      &missing,
					GapStartTS:        startGap,
					GapEndTS:          evTS,
					DetectedAtOrdinal: ev.Ordinal,
					Details:           fmt.Sprintf("missing %d sequence numbers on %s", missing, seqKey),
				}
				if err := emit(domain.DeliveredItem{
					ScheduledTS:    evTS,
					VirtualClockTS: clk.Now().UTC(),
					Gap:            gap,
				}); err != nil {
					paused = true
					runErr = err
					break
				}
			}
			sourceSeqState[seqKey] = *ev.SourceSeq
		}

		// 5. Fault injection rules targeting this event.
		dropped := false
		duplicateInject := false
		injectedTag := ""
		if cfg.FaultPlan != nil {
			for _, rule := range cfg.FaultPlan.Match(ev) {
				faultsInjected++
				switch rule.Kind {
				case fault.KindDelay:
					d := time.Duration(rule.DelayMS) * time.Millisecond
					if err := clk.Sleep(ctx, d); err != nil {
						paused = true
						runErr = err
						break
					}
					injectedTag = "delay:" + rule.ID
				case fault.KindDisconnectGap:
					gap := &domain.GapMarker{
						SchemaVersion:     domain.SchemaGapV1,
						GapID:             domain.ComputeGapID(ev.Source, ev.Instrument, domain.GapReasonSourceDisconnect, ev.Ordinal, evTS, evTS),
						Source:            ev.Source,
						Instrument:        ev.Instrument,
						Reason:            domain.GapReasonSourceDisconnect,
						GapStartTS:        evTS,
						GapEndTS:          evTS,
						DetectedAtOrdinal: ev.Ordinal,
						Details:           domain.Redact("fault injected disconnect: " + rule.Details),
					}
					if err := emit(domain.DeliveredItem{
						ScheduledTS:    evTS,
						VirtualClockTS: clk.Now().UTC(),
						InjectedFault:  "disconnect_gap:" + rule.ID,
						Gap:            gap,
					}); err != nil {
						paused = true
						runErr = err
						break
					}
				case fault.KindDrop:
					dropped = true
					if rule.EmitGap {
						gap := &domain.GapMarker{
							SchemaVersion:     domain.SchemaGapV1,
							GapID:             domain.ComputeGapID(ev.Source, ev.Instrument, domain.GapReasonFaultInjectedDrop, ev.Ordinal, evTS, evTS),
							Source:            ev.Source,
							Instrument:        ev.Instrument,
							Reason:            domain.GapReasonFaultInjectedDrop,
							GapStartTS:        evTS,
							GapEndTS:          evTS,
							DetectedAtOrdinal: ev.Ordinal,
							Details:           domain.Redact("fault injected drop: " + rule.Details),
						}
						if err := emit(domain.DeliveredItem{
							ScheduledTS:    evTS,
							VirtualClockTS: clk.Now().UTC(),
							InjectedFault:  "drop:" + rule.ID,
							Gap:            gap,
						}); err != nil {
							paused = true
							runErr = err
							break
						}
					}
				case fault.KindDuplicate:
					duplicateInject = true
					injectedTag = "duplicate:" + rule.ID
				}
				if runErr != nil {
					break
				}
			}
			if runErr != nil {
				break
			}
		}

		if !dropped {
			evCopy := ev
			if err := emit(domain.DeliveredItem{
				ScheduledTS:       evTS,
				VirtualClockTS:    clk.Now().UTC(),
				UsedReceiveFallbk: usedFallback,
				InjectedFault:     injectedTag,
				Event:             &evCopy,
			}); err != nil {
				paused = true
				runErr = err
				break
			}
			if duplicateInject {
				evDup := ev
				if err := emit(domain.DeliveredItem{
					ScheduledTS:       evTS,
					VirtualClockTS:    clk.Now().UTC(),
					UsedReceiveFallbk: usedFallback,
					InjectedFault:     injectedTag,
					Event:             &evDup,
				}); err != nil {
					paused = true
					runErr = err
					break
				}
			}
		}

		lastAxisTS = domain.PtrTime(evTS)
		nextIdx = i + 1
		processedThisRun++

		if cfg.CheckpointPath != "" && cfg.CheckpointEvery > 0 && processedThisRun%cfg.CheckpointEvery == 0 {
			if _, err := checkpoint.Save(cfg.CheckpointPath, buildCursor(nextIdx)); err != nil {
				runErr = err
				break
			}
		}
	}

	// Drain consumer goroutine cleanly.
	close(queue)
	consumerErr := <-errCh
	if consumerErr != nil && (runErr == nil || ctx.Err() == nil) {
		runErr = consumerErr
	}

	finalCursor := buildCursor(nextIdx)
	if cfg.CheckpointPath != "" && (paused || nextIdx == uint64(len(ordered))) {
		saved, saveErr := checkpoint.Save(cfg.CheckpointPath, finalCursor)
		if saveErr != nil && runErr == nil {
			runErr = saveErr
		} else if saveErr == nil {
			finalCursor = saved
		}
	}

	metrics.EventsDelivered = deliveredEvents
	metrics.GapsEmitted = deliveredGaps
	metrics.DuplicatesSkipped = skippedDuplicates
	metrics.FaultsInjected = faultsInjected
	metrics.VirtualElapsedMS = clk.TotalSlept().Milliseconds()
	metrics.WallElapsedNS = time.Since(wallStart).Nanoseconds()
	metrics.StreamSHA256 = runningHash
	metrics.Paused = paused && nextIdx < uint64(len(ordered))
	metrics.Completed = !metrics.Paused && nextIdx == uint64(len(ordered)) && runErr == nil
	if runErr != nil {
		code := string(domain.CodeOf(runErr))
		metrics.ErrorCounts[code]++
	}

	if cfg.Logger != nil {
		cfg.Logger.Info("replay_finished", "replay run ended", map[string]string{
			"run_id":        cfg.RunID,
			"completed":     strconv.FormatBool(metrics.Completed),
			"paused":        strconv.FormatBool(metrics.Paused),
			"delivered":     strconv.FormatUint(metrics.EventsDelivered, 10),
			"gaps":          strconv.FormatUint(metrics.GapsEmitted, 10),
			"duplicates":    strconv.FormatUint(metrics.DuplicatesSkipped, 10),
			"stream_sha256": metrics.StreamSHA256,
		})
	}

	return RunResult{
		Metrics: metrics,
		Cursor:  finalCursor,
	}, runErr
}

func validateConfig(cfg *Config, manifest domain.ReplayManifest) error {
	if cfg.Mode == "" {
		cfg.Mode = domain.ModeFixture
	}
	if !domain.ValidExecutionMode(cfg.Mode) {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid execution mode %q", cfg.Mode))
	}
	if err := manifest.Validate(cfg.AllowPrivate); err != nil {
		return err
	}
	if cfg.Axis == "" {
		cfg.Axis = domain.AxisEventTime
	}
	if !domain.ValidTimeAxis(cfg.Axis) {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid time_axis %q", cfg.Axis))
	}
	if cfg.SpeedFactor < 0 {
		return domain.NewError(domain.ErrInvalidInput, "speed_factor must be >= 0")
	}
	if cfg.FaultPlan != nil {
		if err := cfg.FaultPlan.Validate(); err != nil {
			return err
		}
	}
	if cfg.RunID == "" {
		cfg.RunID = "run_" + manifest.ManifestID
	}
	if cfg.CorrelationID == "" {
		cfg.CorrelationID = obs.CorrelationID(manifest.ManifestID, manifest.Provenance.Seed, string(cfg.Axis))
	}
	return nil
}
