"""Fixed-seed synthetic lineage fixtures (T003). Validation is synthetic-only.

Exports are loaded lazily so ``python -m celllineage.synthetic.generator``
does not double-import the generator module.
"""

from typing import Any

__all__ = [
    "BASE_CATEGORY_COUNTS",
    "CATEGORIES",
    "DEFAULT_FIXTURE_COUNT",
    "DEFAULT_SEED",
    "GENERATOR_VERSION",
    "HOLDOUT_MODULUS",
    "INJECTED_CATEGORIES",
    "MAX_GAP_FRAMES",
    "SUBTYPE_WEIGHTS",
    "Fixture",
    "TruthLabel",
    "build_manifest",
    "canonical_payload",
    "generate_fixtures",
    "is_holdout_id",
    "payload_sha256",
    "write_fixtures_jsonl",
    "write_manifest",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from celllineage.synthetic import generator

        return getattr(generator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
