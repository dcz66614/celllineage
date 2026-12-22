"""Local Streamlit UI (T009/T010). Binds 127.0.0.1, usage stats disabled.

Importing this package stays light: ``app`` (and Streamlit) are only
loaded when the UI is actually run, e.g.::

    streamlit run src/celllineage/ui/app.py --server.address 127.0.0.1

Modules: ``app`` (import/mapping/config/export), ``overview`` (KPI,
rule-category counts, severity filter), ``lineage_view`` (time-layered
parent-child graph) and ``track_inspector`` (XY trajectories, per-track
table, issue evidence). The UI reads frozen core/io/synthetic interfaces
only and contains no network client code (PROJECT_BOOK section 11).
"""
