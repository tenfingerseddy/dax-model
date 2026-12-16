"""Clean-room local DAX authoring and optimization evaluation harness."""

from dax_eval.checker import (
    DaxGradeResult,
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
)
from dax_eval.tmdl import load_tmdl_schema

__all__ = [
    "DaxGradeResult",
    "check_dax_safety",
    "check_schema_refs",
    "count_antipatterns",
    "extract_candidate",
    "grade_item",
    "load_tmdl_schema",
]
