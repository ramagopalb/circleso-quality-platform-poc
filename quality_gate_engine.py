"""
quality_gate_engine.py

CI/CD Quality Gate Engine for Circle.so platform.
Provides smart test selection, flakiness tracking, risk scoring,
and quality gate pass/fail enforcement.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class GateStatus(Enum):
    PASS = "pass"
    FAIL = "fail"
    WARN = "warn"
    SKIP = "skip"


class FailureCategory(Enum):
    FLAKY = "flaky"
    INFRASTRUCTURE = "infrastructure"
    ASSERTION = "assertion"
    TIMEOUT = "timeout"
    DEPENDENCY = "dependency"
    UNKNOWN = "unknown"


@dataclass
class TestResult:
    test_id: str
    name: str
    duration_ms: float
    passed: bool
    failure_category: Optional[FailureCategory] = None
    error_message: Optional[str] = None
    retries: int = 0
    tags: List[str] = field(default_factory=list)

    @property
    def is_flaky(self) -> bool:
        return self.retries > 0 and self.passed

    def to_dict(self) -> dict:
        return {
            "test_id": self.test_id,
            "name": self.name,
            "duration_ms": self.duration_ms,
            "passed": self.passed,
            "failure_category": self.failure_category.value if self.failure_category else None,
            "error_message": self.error_message,
            "retries": self.retries,
            "tags": self.tags,
            "is_flaky": self.is_flaky,
        }


@dataclass
class QualityGateConfig:
    max_flaky_rate: float = 0.05        # 5% max flaky rate
    min_pass_rate: float = 0.95         # 95% min pass rate
    max_avg_duration_ms: float = 30000  # 30s avg duration threshold
    max_new_failures: int = 0           # zero new failures allowed
    require_coverage: bool = True
    min_coverage_pct: float = 80.0


@dataclass
class FlakinessStat:
    test_id: str
    total_runs: int = 0
    flaky_runs: int = 0
    failure_runs: int = 0

    @property
    def flakiness_rate(self) -> float:
        if self.total_runs == 0:
            return 0.0
        return self.flaky_runs / self.total_runs

    @property
    def failure_rate(self) -> float:
        if self.total_runs == 0:
            return 0.0
        return self.failure_runs / self.total_runs

    def record(self, result: TestResult) -> None:
        self.total_runs += 1
        if result.is_flaky:
            self.flaky_runs += 1
        if not result.passed:
            self.failure_runs += 1


class FlakinesTracker:
    """Tracks per-test flakiness statistics across runs."""

    def __init__(self) -> None:
        self._stats: Dict[str, FlakinessStat] = {}

    def record(self, result: TestResult) -> None:
        if result.test_id not in self._stats:
            self._stats[result.test_id] = FlakinessStat(test_id=result.test_id)
        self._stats[result.test_id].record(result)

    def get_stat(self, test_id: str) -> Optional[FlakinessStat]:
        return self._stats.get(test_id)

    def get_flaky_tests(self, threshold: float = 0.1) -> List[FlakinessStat]:
        return [s for s in self._stats.values() if s.flakiness_rate >= threshold]

    def overall_flaky_rate(self) -> float:
        total = sum(s.total_runs for s in self._stats.values())
        flaky = sum(s.flaky_runs for s in self._stats.values())
        return flaky / total if total > 0 else 0.0

    def summary(self) -> dict:
        return {
            "total_tests_tracked": len(self._stats),
            "overall_flaky_rate": self.overall_flaky_rate(),
            "flaky_tests_above_10pct": len(self.get_flaky_tests(0.10)),
            "flaky_tests_above_5pct": len(self.get_flaky_tests(0.05)),
        }


class RiskScorer:
    """Scores test suites and changes by risk level."""

    # Tag-based risk weights
    TAG_WEIGHTS: Dict[str, float] = {
        "payment": 3.0,
        "auth": 2.5,
        "critical": 2.0,
        "api": 1.5,
        "ui": 1.2,
        "smoke": 1.0,
        "unit": 0.5,
    }

    def score_test(self, result: TestResult) -> float:
        base = 1.0
        for tag in result.tags:
            base *= self.TAG_WEIGHTS.get(tag.lower(), 1.0)
        if not result.passed:
            base *= 2.0
        if result.is_flaky:
            base *= 1.5
        return round(base, 3)

    def score_suite(self, results: List[TestResult]) -> dict:
        if not results:
            return {"total_risk": 0.0, "avg_risk": 0.0, "max_risk": 0.0, "high_risk_count": 0}
        scores = [self.score_test(r) for r in results]
        return {
            "total_risk": round(sum(scores), 3),
            "avg_risk": round(sum(scores) / len(scores), 3),
            "max_risk": round(max(scores), 3),
            "high_risk_count": sum(1 for s in scores if s >= 2.0),
        }


class QualityGateEngine:
    """
    Core quality gate enforcer. Evaluates test run results
    against configured thresholds and issues pass/fail verdicts.
    """

    def __init__(self, config: Optional[QualityGateConfig] = None) -> None:
        self.config = config or QualityGateConfig()
        self.tracker = FlakinesTracker()
        self.scorer = RiskScorer()

    def evaluate(
        self,
        results: List[TestResult],
        coverage_pct: Optional[float] = None,
        baseline_failures: Optional[List[str]] = None,
    ) -> Tuple[GateStatus, List[str]]:
        """
        Evaluate a test run against quality gates.

        Returns (GateStatus, list_of_violation_messages).
        """
        violations: List[str] = []

        if not results:
            return GateStatus.WARN, ["No test results provided"]

        for r in results:
            self.tracker.record(r)

        total = len(results)
        passed = sum(1 for r in results if r.passed)
        pass_rate = passed / total

        # Gate 1: pass rate
        if pass_rate < self.config.min_pass_rate:
            violations.append(
                f"Pass rate {pass_rate:.1%} below minimum {self.config.min_pass_rate:.1%}"
            )

        # Gate 2: flakiness rate
        flaky_rate = self.tracker.overall_flaky_rate()
        if flaky_rate > self.config.max_flaky_rate:
            violations.append(
                f"Flakiness rate {flaky_rate:.1%} exceeds maximum {self.config.max_flaky_rate:.1%}"
            )

        # Gate 3: avg duration
        avg_dur = sum(r.duration_ms for r in results) / total
        if avg_dur > self.config.max_avg_duration_ms:
            violations.append(
                f"Avg duration {avg_dur:.0f}ms exceeds {self.config.max_avg_duration_ms:.0f}ms"
            )

        # Gate 4: new failures
        if baseline_failures is not None:
            new_failures = [
                r for r in results
                if not r.passed and r.test_id not in baseline_failures
            ]
            if len(new_failures) > self.config.max_new_failures:
                violations.append(
                    f"{len(new_failures)} new failures introduced (max {self.config.max_new_failures})"
                )

        # Gate 5: coverage
        if self.config.require_coverage and coverage_pct is not None:
            if coverage_pct < self.config.min_coverage_pct:
                violations.append(
                    f"Coverage {coverage_pct:.1f}% below minimum {self.config.min_coverage_pct:.1f}%"
                )

        if violations:
            return GateStatus.FAIL, violations
        return GateStatus.PASS, []

    def classify_failure(self, error_message: str) -> FailureCategory:
        """Classify a test failure by error message pattern."""
        msg = error_message.lower()
        if any(k in msg for k in ["timeout", "timed out", "deadline"]):
            return FailureCategory.TIMEOUT
        if any(k in msg for k in ["connection", "socket", "network", "dns"]):
            return FailureCategory.INFRASTRUCTURE
        if any(k in msg for k in ["assertionerror", "expected ", "actual ", "mismatch"]):
            return FailureCategory.ASSERTION
        if any(k in msg for k in ["import", "module", "dependency", "not found"]):
            return FailureCategory.DEPENDENCY
        if any(k in msg for k in ["intermittent", "retry", "flak"]):
            return FailureCategory.FLAKY
        return FailureCategory.UNKNOWN

    def gate_report(self, results: List[TestResult], coverage_pct: Optional[float] = None) -> dict:
        """Generate a full quality gate report."""
        status, violations = self.evaluate(results, coverage_pct)
        risk = self.scorer.score_suite(results)
        flakiness = self.tracker.summary()

        total = len(results)
        passed_count = sum(1 for r in results if r.passed)
        categories: Dict[str, int] = {}
        for r in results:
            if not r.passed and r.failure_category:
                cat = r.failure_category.value
                categories[cat] = categories.get(cat, 0) + 1

        return {
            "gate_status": status.value,
            "violations": violations,
            "summary": {
                "total": total,
                "passed": passed_count,
                "failed": total - passed_count,
                "pass_rate": round(passed_count / total, 4) if total else 0,
                "avg_duration_ms": round(sum(r.duration_ms for r in results) / total, 2) if total else 0,
            },
            "flakiness": flakiness,
            "risk": risk,
            "failure_categories": categories,
            "coverage_pct": coverage_pct,
        }


def make_test_id(name: str) -> str:
    """Generate a deterministic test ID from a name."""
    return hashlib.md5(name.encode()).hexdigest()[:12]


def build_result(
    name: str,
    passed: bool = True,
    duration_ms: float = 100.0,
    retries: int = 0,
    tags: Optional[List[str]] = None,
    error_message: Optional[str] = None,
    failure_category: Optional[FailureCategory] = None,
) -> TestResult:
    return TestResult(
        test_id=make_test_id(name),
        name=name,
        duration_ms=duration_ms,
        passed=passed,
        retries=retries,
        tags=tags or [],
        error_message=error_message,
        failure_category=failure_category,
    )
