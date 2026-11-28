# Operating the fixture replay

## Setup and commands

Use Python 3.9+ and Make from the project directory. The default mode is `fixture`. `.env.example` lists the one supported environment setting. A caller can set `TRADING_MODE` in the shell. The CLI does not load dotenv files.

```sh
make setup
make demo
make report REPORT=build/study.json
make test integration-test
```

A clean runtime needs no package install. For the full verification gate, stage the hash-pinned Ruff wheel with `make setup-tools`, then run `make ci`. If a trusted wheelhouse is mounted, the setup step can also run offline:

```sh
PIP_NO_INDEX=1 PIP_FIND_LINKS=/path/to/wheelhouse make setup-tools
make ci
```

Use `make lint` for Ruff lint, security rules and formatting. `make security` checks imports, the empty runtime lock, the pinned tool's dated advisory snapshot, and common credential patterns in source-controlled project content. Refresh the release advisory metadata and wheel hashes when changing the tool pin. The repository CI workflow stages the tool before running the full check in a Linux network namespace with networking disabled.

## Exchange a fixture or replay a prefix

```sh
export PYTHONPATH=src
python3 -m india_regime export-fixture --output build/panel.json
python3 -m india_regime run --panel build/panel.json --output build/replayed.json
python3 -m india_regime run --panel build/panel.json \
  --as-of 2024-06-10T10:05:00Z --output build/june.json
```

To create a new generated workload, copy `fixtures/cash.v1.json`, change its seed or session count, and pass `--recipe`. Use `--config` for a separate versioned model configuration. Exported panels omit the truth map, so replaying a panel reproduces estimates but omits synthetic recovery statistics.

## Job status and diagnosis

Structured stderr carries one job count, a random correlation ID, status, success or failure count, elapsed milliseconds and a public error category on failure. Stdout contains the summary. A successful exit means the replay completed. Inspect `diagnostics` for incomplete coverage, failed refits, score normalization error and feature/decision reason counts.

- `invalid_input` covers malformed JSON, configuration, schema, prices, timestamps and duplicate observations. Fix the local input and rerun.
- `unsupported_capability` or `permission_denied` indicates an unsupported request, mode or source. Use the local fixture and daily cash capability.
- `source_unavailable` as a job failure means a file could not be read or the cutoff precedes all completed sessions. As a decision reason it means no bar had arrived by that session's cutoff.
- `stale_input`, `missing_index` and `missing_breadth` explain abstention on incomplete data. Inspect the timestamps, universe and missing fields. A new return window takes five complete returns after an index gap.
- `training_warmup` and `insufficient_training` explain a missing model. The latter can reflect poor coverage or degenerate clusters. `low_confidence` retains scores so the caller can identify the competing states.
- `output_unavailable` means publication failed. Check destination permissions and free space. The prior complete report remains available if a replacement could not be published.

## Reset, deletion and recovery

Runtime state lives in the output path you select. To reset the local demo, delete its generated `build/` directory and rerun `make report`. Delete explicitly exported copies separately. The pinned recipe and configuration regenerate the fixture. Keep the original snapshot for replay of a custom panel. A process killed mid-write can leave a temporary file in the output directory. After stopping its writer, discard the incomplete file and rerun. Use distinct output paths for concurrent studies that need independent retention.
