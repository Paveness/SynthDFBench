"""Versioned manifest primitives; no dependency on the generator."""
from .schema import SCHEMA_VERSION, canonical_json, load_json, case_id

__all__ = ["SCHEMA_VERSION", "canonical_json", "load_json", "case_id"]
