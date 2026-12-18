"""Clean-room local DAX authoring and optimization benchmark harness."""

from dax_eval.checker import (
    DaxGradeResult,
    check_dax_safety,
    check_schema_refs,
    count_antipatterns,
    extract_candidate,
    grade_item,
)
from dax_eval.parser_bridge import ExternalSyntaxFn, make_command_syntax_checker

__all__ = [
    "DaxGradeResult",
    "ExternalSyntaxFn",
    "check_dax_safety",
    "check_schema_refs",
    "count_antipatterns",
    "extract_candidate",
    "grade_item",
    "make_command_syntax_checker",
]
