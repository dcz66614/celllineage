# Third-party notices

CellLineage itself is MIT-licensed (see `LICENSE`). This file inventories
every third-party package in `uv.lock` — 40 runtime packages
(direct + transitive) and 13 dev-only packages — with the locked
version, the license **as read from the installed package metadata in
`.venv`** (`License-Expression` field first, then `License`, then the
`License ::` classifier; the source field is noted where it is not a
SPDX expression), and what the package is used for. Versions are the
`uv.lock` pins, cross-checked against the installed distributions.
Read on 2026-12-22 from the environment recorded in
`evidence/environment.txt` (Python 3.12.3, Linux x86_64).

Method note: licenses were read programmatically from
`importlib.metadata`, not from memory or web pages. Three packages
(`itsdangerous`, `jinja2`, plus dev-only `pathspec`) carry only a
`License ::` classifier in their metadata, so the classifier text is
quoted verbatim rather than converted to an SPDX identifier. One dev
package (`colorama`, win32-only) is not installed in this Linux
environment, so its license could not be read and is marked UNKNOWN
below — it must be verified before any Windows distribution.

No code from Pycellin, TrackMate, GEFF, traccuracy, Cellpose, or SAM2 is
used, copied, or depended on (PROJECT_BOOK §11); see
`docs/COMPETITOR_BOUNDARY.md`. The build backend declared in
`pyproject.toml` is `hatchling`; it is not in `uv.lock` and not installed
in `.venv` (uv builds in an isolated environment), so it has no locked
version or locally read license to record here.

## Runtime dependencies (40)

Direct runtime dependencies declared in `pyproject.toml`: `numpy`,
`pandas`, `networkx`, `pydantic>=2`, `streamlit`, `plotly`. Everything
else below is transitive, pulled in by those six (mostly by Streamlit).

| Package | Locked version | License (as read from installed metadata) | Purpose / how it enters |
|---|---|---|---|
| altair | 6.4.0 | `BSD-3-Clause` | Transitive via streamlit (charting) |
| annotated-types | 0.8.0 | `MIT` | Transitive via pydantic (constraint types) |
| anyio | 4.16.0 | `MIT` | Transitive via streamlit/starlette (async runtime) |
| attrs | 26.1.0 | `MIT` | Transitive via jsonschema/referencing |
| certifi | 2026.11.20 | `MPL-2.0` (License field) | Transitive via requests (CA bundle). Network-capable chain; never imported by CellLineage code |
| charset-normalizer | 3.5.3 | `MIT` (License field) | Transitive via requests. Never imported by CellLineage code |
| click | 8.5.1 | `BSD-3-Clause` | Transitive via streamlit/uvicorn (CLI toolkit) |
| h11 | 0.16.0 | `MIT` (License field) | Transitive via uvicorn (HTTP/1.1 implementation for the local UI server) |
| idna | 3.22 | `BSD-3-Clause` | Transitive via anyio/requests (IDNA encoding) |
| itsdangerous | 2.2.0 | `License :: OSI Approved :: BSD License` (classifier only; no License/License-Expression field in metadata) | Transitive via streamlit (signed data) |
| jinja2 | 3.1.6 | `License :: OSI Approved :: BSD License` (classifier only; no License/License-Expression field in metadata) | Transitive via altair/pydeck (templating) |
| jsonschema | 4.26.0 | `MIT` | Transitive via altair (JSON Schema validation) |
| jsonschema-specifications | 2025.9.1 | `MIT` | Transitive via jsonschema (meta-schemas) |
| markupsafe | 3.0.4 | `BSD-3-Clause` | Transitive via jinja2 (HTML escaping) |
| narwhals | 2.31.0 | `MIT` | Transitive via altair/plotly (dataframe compatibility) |
| networkx | 3.7 | `BSD-3-Clause` | Direct dependency (PROJECT_BOOK §7 graph stack). Not imported by `src/` at this commit — lineage graph checks are hand-rolled |
| numpy | 2.5.5 | `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0` | Direct dependency (PROJECT_BOOK §7 numerical stack). Imported lazily by `core/rules_motion.py` for the exact pair-sum quantile at large pair counts (stdlib fallback if absent) |
| packaging | 26.4 | `Apache-2.0 OR BSD-2-Clause` | Transitive via altair/plotly/streamlit (version handling) |
| pandas | 3.1.2 | `BSD-3-Clause` | Direct dependency (PROJECT_BOOK §7 table stack). Not imported by `src/` at this commit — CSV I/O is stdlib `csv` |
| pillow | 13.0.0 | `MIT-CMU` | Transitive via streamlit (imaging) |
| plotly | 7.2.0 | `MIT` | Direct: lineage/track charts in the UI (`ui/overview.py`, `ui/lineage_view.py`, `ui/track_inspector.py`) |
| protobuf | 7.37.1 | `BSD-3-Clause` (License field) | Transitive via streamlit (serialization) |
| pyarrow | 26.0.1 | `Apache-2.0` | Transitive via streamlit (Arrow tables) |
| pydantic | 2.14.4 | `MIT` | Direct: data contract / report schema models (`core/types.py`, `core/report.py`) |
| pydantic-core | 2.50.5 | `MIT` | Transitive via pydantic (validation core) |
| pydeck | 0.9.4 | `Apache License 2.0` (License field) | Transitive via streamlit (deck.gl maps widget; unused by this UI) |
| python-dateutil | 4.0.0 | `BSD-3-Clause` | Transitive via pandas (date parsing) |
| python-multipart | 0.0.37 | `Apache-2.0` | Transitive via streamlit (upload form parsing) |
| referencing | 0.37.0 | `MIT` | Transitive via jsonschema (JSON referencing) |
| requests | 2.34.2 | `Apache-2.0` (License field) | Transitive via streamlit (HTTP client). Network-capable; never imported by CellLineage code — see privacy note in README |
| rpds-py | 2026.9.1 | `MIT` | Transitive via jsonschema/referencing (persistent data structures) |
| starlette | 1.11.2 | `BSD-3-Clause` | Transitive via streamlit (ASGI framework for the local UI server) |
| streamlit | 1.69.0 | `Apache-2.0` | Direct: local offline UI (`ui/`) |
| typing-extensions | 4.16.0 | `PSF-2.0` | Transitive (backported typing constructs) |
| typing-inspection | 0.4.5 | `MIT` | Transitive via pydantic (typing introspection) |
| tzdata | 2026.6 | `Apache-2.0` (License field) | Transitive via pandas/python-dateutil (IANA time zone data; pandas declares it for win32/emscripten) |
| urllib3 | 2.8.1 | `MIT` | Transitive via requests (HTTP client). Network-capable; never imported by CellLineage code |
| uvicorn | 0.58.0 | `BSD-3-Clause` | Transitive via streamlit (ASGI server; bound to 127.0.0.1 by `.streamlit/config.toml`) |
| watchdog | 7.1.1 | `Apache-2.0` (License field) | Transitive via streamlit (filesystem events; declared for non-emscripten platforms) |
| websockets | 17.4 | `BSD-3-Clause` | Transitive via streamlit (WebSocket protocol for the local UI) |

## Dev-only dependencies (13)

Declared in the `dev` dependency group in `pyproject.toml`
(`pytest`, `hypothesis`, `ruff`, `mypy` plus their transitive closure).
Not needed to run CellLineage; listed for completeness and license
hygiene.

| Package | Locked version | License (as read from installed metadata) | Purpose / how it enters |
|---|---|---|---|
| ast-serialize | 0.13.1 | `MIT` | Dev transitive via mypy |
| colorama | 0.4.6 | UNKNOWN (not installed in this environment; metadata unread) | Dev transitive via pytest, declared for win32 only (`sys_platform == 'win32'`); not installed in this Linux environment, license not read — UNKNOWN |
| hypothesis | 6.177.3 | `MPL-2.0` | Dev: property-based tests |
| iniconfig | 2.3.1 | `MIT` | Dev transitive via pytest |
| librt | 0.17.0 | `MIT` | Dev transitive via mypy (mypyc runtime; declared for non-PyPy) |
| mypy | 2.5.0 | `MIT` | Dev: static type checking (`uv run mypy src`) |
| mypy-extensions | 1.2.0 | `MIT` | Dev transitive via mypy/librt |
| pathspec | 1.1.1 | `License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)` (classifier only; no License/License-Expression field in metadata) | Dev transitive via mypy (gitignore-style matching) |
| pluggy | 1.7.0 | `MIT` (License field) | Dev transitive via pytest (plugin hooks) |
| pygments | 2.21.1 | `BSD-2-Clause` | Dev transitive via pytest (syntax highlighting) |
| pytest | 9.2.0 | `MIT` | Dev: test runner |
| ruff | 0.17.8 | `MIT` | Dev: lint/format check |
| sortedcontainers | 2.4.0 | `Apache 2.0` (License field) | Dev transitive via hypothesis |

## Notes

- The dependency tree contains network-capable libraries (`requests`,
  `urllib3`, `certifi`, `charset-normalizer`, `idna`, via Streamlit).
  CellLineage first-party code never imports them; the offline-privacy
  gate in `tests/privacy/test_offline_privacy.py` scans all of `src/` for
  network imports/calls, external URL references, and environment reads.
  The local UI server stack (`uvicorn`, `starlette`, `websockets`, `h11`)
  serves only the loopback-bound Streamlit UI.
- `pandas` and `networkx` are declared direct dependencies per
  the frozen stack (PROJECT_BOOK §7) but are not imported by `src/` at
  this commit; the audit core is stdlib + `pydantic` (plus a lazy
  `numpy` import in `core/rules_motion.py` for large-input quantiles),
  and the UI adds `streamlit` + `plotly`. They remain in the lock until
  a deliberate dependency decision removes them.
- Platform-conditional entries: `tzdata` (pandas: win32/emscripten),
  `watchdog` (streamlit: non-emscripten), `colorama` (pytest: win32),
  `librt` (mypy: non-PyPy). All except `colorama` are installed and were
  read in this environment.
- License texts themselves ship inside each installed distribution
  (the metadata `License-File` entries); this file records the license
  identity, not the full text.
