from app.engine.types import CheckResult

_CREDIT = {"pass": 1.0, "warn": 0.5, "fail": 0.0}


def js_round(x: float) -> int:
    """Math.round: halves go up (Python's round() goes to even)."""
    import math
    return math.floor(x + 0.5)


def compute_score(results: list[CheckResult]) -> int:
    total = sum(r["weight"] for r in results)
    if total == 0:
        return 0
    earned = sum(r["weight"] * _CREDIT[r["status"]] for r in results)
    return js_round(earned / total * 100)
