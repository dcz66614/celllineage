# CellLineage

Lint your cell tracks before analysis.

CellLineage is a local, offline quality gate for cell-tracking output. After a
tracker (for example TrackMate, Cellpose-based pipelines, or SAM2-based
pipelines) exports a trajectory table, CellLineage audits that table for
deterministic structural problems — duplicate detections, broken parent
references, parent/child time-order violations, lineage cycles, and explicit
division-count errors — and for motion anomalies and pairwise ID-swap
candidates under stated assumptions. Every finding carries a minimal evidence
witness (track IDs, frames, source rows, observed values, and the threshold or
comparison it was judged against) and is exported as a reproducible
`celllineage.report/1` JSON report, an issues CSV, and a standalone HTML
report.

It is not a tracker, not a lineage editor, and not a general lineage-analysis
library. It does not segment images, re-run tracking, or modify your tracks.

## Honest boundaries

- **Synthetic-only validation.** All fixtures, benchmarks, and metrics in this
  repository are generated synthetic data with injected faults. They say
  nothing about accuracy on real microscopy data.
- **Unobservable swaps stay undetermined.** When two cells swap identities in
  a way that leaves coordinates and motion smooth, coordinates and IDs alone
  cannot distinguish a real crossing from an ID swap. CellLineage reports
  `UNDETERMINED` for such cases instead of guessing, and only ever reports a
  swap as a *candidate* (`SUSPECTED`), never as confirmed.
- **Motion findings are warnings.** Speed/acceleration outliers are relative,
  robust-statistic warnings unless you configure an absolute limit with units.
  They are not biological conclusions.
- **Local and private.** Input files are read locally, never uploaded. There
  is no telemetry, no account, and no network call at runtime; the Streamlit
  UI binds to `127.0.0.1` with usage stats disabled.

## Status

Early construction (specification frozen, implementation in progress). The
input contract is documented in [docs/INPUT_SCHEMA.md](docs/INPUT_SCHEMA.md).

## Development

```bash
uv sync
uv run ruff check .
uv run mypy src
uv run pytest -q
uv run python -m celllineage.cli --help
```

Requires Python 3.12. See `evidence/environment.txt` for the machine this was
first built and measured on.

## License

MIT. See [LICENSE](LICENSE).
