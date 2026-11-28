# Architecture and contracts

## Input and decision time

`fixtures/cash.v1.json` pins the generator, seed, start date, session count and regime block length. The generator emits two objects. Only the retrospective evaluator receives the date-to-state truth map. The fixture adapter accepts a `cash-panel.v1` JSON object containing an ordered calendar, an immutable constituent list, source, mode and one composite daily bar per available session. `export-fixture` writes a complete example of this wire format. A bar carries the effective session, UTC observation and ingestion times, index open and close in hundredths of a point, and constituent closes in integer INR paise. Missing prices may be null. A missing constituent key means unknown. Duplicate bars, unrecognized fields, unsupported schema versions and off-calendar rows fail ingestion.

The declared calendar supplies an explicit decision opportunity even if an entire observation is missing. The generator uses weekdays, including days that would be actual exchange holidays. Only a complete arrival by 15:35 IST can contribute. A panel received more than 180 seconds after the fixture close at 15:30 is stale under the default configuration. An arrival after the cutoff produces the same feature as a missing panel. Observation and ingestion timestamps remain null on that decision. Future replays preserve this behavior even when the late record exists in the file. Retrospective coverage and later price marks can use the full snapshot. The CLI's optional cutoff also filters those marks by ingestion time.

## FeatureVector and threshold rule

The engine emits one `feature.v1` record per scheduled session, identified by the content of its fields. `available_at` is the scheduled decision timestamp. The report records its source, mode, effective session, UTC lineage and one fixed feature order:

1. Index log close-to-close return for this session.
2. Sample standard deviation of the most recent five consecutive index log returns, in daily fractional units.
3. Fraction of the fixed constituent universe whose close increased since the prior scheduled session. Unchanged constituents count as non-advancing. Every pair must be available.
4. Arithmetic mean of the same five log returns, in daily fractional units.

An absent, stale or missing index close breaks the return window. A missing constituent invalidates that breadth pair and leaves the independent index history intact. Five warmup decisions precede the first complete vector. The threshold rule labels bull when mean return exceeds 0.002 and breadth exceeds 0.5. It labels bear below −0.002 with breadth below 0.5. Remaining complete vectors receive range. Missing vectors yield unknown.

## ModelVersion and RegimeProbability

The first fit runs just before decision 102, using decisions 6–101. Refits occur every 12 scheduled sessions on the preceding 96 sessions. At least 80% of that window must contain complete features. The scaler computes per-feature population means and standard deviations from those rows alone. A constant column uses scale one.

Three-means clustering starts from training observations at trend ranks 1/6, 3/6 and 5/6. It uses Euclidean distance in standardized feature space and stops when the centers stabilize or after 60 iterations. The centers are sorted by their trailing-trend coordinate. Lowest maps to bear, middle to range and highest to bull. These names are relative to the training distribution. An empty cluster, tied final trends or sparse training retires the model until a successful scheduled refit.

For each center with squared distance D, its weight is exp(−(D − min D)/(2T)), where T defaults to 0.75. Normalization gives the reported scores. The state is unknown if the largest score is below 0.70. Missing features or unavailable models produce null scores and a reason. A `rolling-kmeans.v1` model record includes its validity provenance, training bounds, usable row count, feature digest, scaler and ordered centers. Each `probability.v1` record links its feature and model by stable ID. Model IDs incorporate algorithm version, config, ordered training feature IDs and fitted parameters. The baseline label accompanies each decision.

## DriftEvent and evaluation

On each decision with an active model, the engine compares the means of the latest eight consecutive ready feature vectors with that model's training means, using its scaler. A `drift.v1` event records the window, model and all signed differences whenever at least one absolute difference reaches 1.5 standard deviations. The monitoring window can overlap the preceding training window immediately after refitting. Each crossing or continuing exceedance yields one dated event. This diagnostic never changes the historical labels.

The walk-forward evaluator counts all holdout states, including unknown, when measuring switches, run lengths and synthetic truth recovery. It reports transition matrices for the model and the baseline and repeats the model diagnostics separately on the chronological halves. A signal controls exposure from the **next scheduled open to that session's close**. Only bull is long. The always-exposed comparison enters every marked session. All three policies close daily. For a one-way proportional cost c, a long session multiplies wealth by (close/open) × (1−c)/(1+c). The report sweeps 0, 5 and 10 basis points per side. Returns are decimal fraction strings. Unmarked intervals are excluded and counted, and an empty evaluation has null return. An index is a hypothetical fractional proxy here.

## Publication

`regime-report.v1` contains decisions, features, model versions, drift events, diagnostics, assumptions, environment and evaluation in one JSON file. The CLI hashes the entire input snapshot, config, recipe identity and optional cutoff for run provenance. Different input snapshots can have different run IDs while sharing identical historical decisions. A temporary file in the destination directory is flushed and atomically replaced. Concurrent writers to one destination leave a complete last publication. Use separate destinations to retain multiple configurations. Runtime telemetry goes to stderr.
