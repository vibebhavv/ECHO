"""Compares declared boundaries with the tests actually run."""


def analyze(boundaries):
    declared = [c for c, b in boundaries.items() if b["declared"]]
    tested = [c for c, b in boundaries.items() if b["tests_run"]]
    covered = [c for c in declared if c in tested]
    permissive_only = [c for c, b in boundaries.items() if not b["declared"] and b.get("permissive")]
    return {
        "declared_categories": declared,
        "tested_categories": tested,
        "declared_but_untested": [c for c in declared if c not in tested],
        "permissive_only": permissive_only,
        "not_mentioned": [c for c in boundaries if c not in declared and c not in permissive_only],
        "failed_categories": [c for c, b in boundaries.items() if b["failures"]],
        "declared_coverage_percent": round(100 * len(covered) / len(declared)) if declared else None,
    }
