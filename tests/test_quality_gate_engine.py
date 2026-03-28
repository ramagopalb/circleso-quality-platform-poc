"""
Tests for quality_gate_engine.py
"""
import pytest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from quality_gate_engine import (
    GateStatus,
    FailureCategory,
    TestResult,
    QualityGateConfig,
    FlakinessStat,
    FlakinesTracker,
    RiskScorer,
    QualityGateEngine,
    make_test_id,
    build_result,
)


# ──────────────────────────────────────────────────────────────
# TestResult
# ──────────────────────────────────────────────────────────────

class TestTestResult:
    def test_passed_result_not_flaky(self):
        r = build_result("test_a", passed=True, retries=0)
        assert r.is_flaky is False

    def test_result_with_retry_and_pass_is_flaky(self):
        r = build_result("test_b", passed=True, retries=1)
        assert r.is_flaky is True

    def test_failed_result_with_retry_not_flaky(self):
        r = build_result("test_c", passed=False, retries=2)
        assert r.is_flaky is False

    def test_to_dict_contains_expected_keys(self):
        r = build_result("test_d", passed=True)
        d = r.to_dict()
        assert "test_id" in d
        assert "name" in d
        assert "passed" in d
        assert "is_flaky" in d
        assert "failure_category" in d

    def test_failure_category_serialised(self):
        r = build_result("test_e", passed=False,
                         failure_category=FailureCategory.ASSERTION,
                         error_message="Expected true")
        d = r.to_dict()
        assert d["failure_category"] == "assertion"

    def test_tags_in_dict(self):
        r = build_result("test_f", tags=["smoke", "api"])
        assert r.to_dict()["tags"] == ["smoke", "api"]

    def test_make_test_id_deterministic(self):
        assert make_test_id("hello") == make_test_id("hello")

    def test_make_test_id_different_names(self):
        assert make_test_id("alpha") != make_test_id("beta")

    def test_make_test_id_length_12(self):
        assert len(make_test_id("some_test")) == 12


# ──────────────────────────────────────────────────────────────
# FlakinessStat
# ──────────────────────────────────────────────────────────────

class TestFlakinessStat:
    def test_initial_rates_are_zero(self):
        stat = FlakinessStat(test_id="x")
        assert stat.flakiness_rate == 0.0
        assert stat.failure_rate == 0.0

    def test_records_flaky_run(self):
        stat = FlakinessStat(test_id="x")
        r = build_result("x", passed=True, retries=1)
        stat.record(r)
        assert stat.flakiness_rate == 1.0

    def test_records_failure_run(self):
        stat = FlakinessStat(test_id="x")
        r = build_result("x", passed=False)
        stat.record(r)
        assert stat.failure_rate == 1.0

    def test_mixed_runs(self):
        stat = FlakinessStat(test_id="x")
        stat.record(build_result("x", passed=True))
        stat.record(build_result("x", passed=True))
        stat.record(build_result("x", passed=True, retries=1))
        assert stat.total_runs == 3
        assert stat.flaky_runs == 1
        assert round(stat.flakiness_rate, 4) == round(1/3, 4)


# ──────────────────────────────────────────────────────────────
# FlakinesTracker
# ──────────────────────────────────────────────────────────────

class TestFlakinesTracker:
    def test_records_multiple_tests(self):
        tracker = FlakinesTracker()
        tracker.record(build_result("t1", passed=True, retries=1))
        tracker.record(build_result("t2", passed=True))
        assert tracker.get_stat(make_test_id("t1")) is not None
        assert tracker.get_stat(make_test_id("t2")) is not None

    def test_overall_flaky_rate_zero_no_flaky(self):
        tracker = FlakinesTracker()
        tracker.record(build_result("t1", passed=True))
        tracker.record(build_result("t2", passed=True))
        assert tracker.overall_flaky_rate() == 0.0

    def test_overall_flaky_rate_nonzero(self):
        tracker = FlakinesTracker()
        tracker.record(build_result("t1", passed=True, retries=1))
        tracker.record(build_result("t2", passed=True))
        assert tracker.overall_flaky_rate() == 0.5

    def test_get_flaky_tests_threshold(self):
        tracker = FlakinesTracker()
        for _ in range(3):
            tracker.record(build_result("t1", passed=True, retries=1))
        for _ in range(7):
            tracker.record(build_result("t1", passed=True))
        # flakiness rate = 3/10 = 30%
        flaky = tracker.get_flaky_tests(threshold=0.2)
        assert len(flaky) == 1

    def test_get_flaky_tests_empty(self):
        tracker = FlakinesTracker()
        assert tracker.get_flaky_tests() == []

    def test_summary_keys(self):
        tracker = FlakinesTracker()
        tracker.record(build_result("t1", passed=True))
        s = tracker.summary()
        assert "total_tests_tracked" in s
        assert "overall_flaky_rate" in s

    def test_unknown_stat_returns_none(self):
        tracker = FlakinesTracker()
        assert tracker.get_stat("nonexistent") is None


# ──────────────────────────────────────────────────────────────
# RiskScorer
# ──────────────────────────────────────────────────────────────

class TestRiskScorer:
    def test_default_score_is_one(self):
        scorer = RiskScorer()
        r = build_result("t", passed=True)
        assert scorer.score_test(r) == 1.0

    def test_critical_tag_multiplies(self):
        scorer = RiskScorer()
        r = build_result("t", tags=["critical"])
        assert scorer.score_test(r) == 2.0

    def test_payment_tag_higher_risk(self):
        scorer = RiskScorer()
        r = build_result("t", tags=["payment"])
        assert scorer.score_test(r) > 1.0

    def test_failed_doubles_score(self):
        scorer = RiskScorer()
        base = scorer.score_test(build_result("t", passed=True))
        failed = scorer.score_test(build_result("t", passed=False))
        assert failed == base * 2.0

    def test_flaky_multiplies_score(self):
        scorer = RiskScorer()
        r_normal = build_result("t", passed=True, retries=0)
        r_flaky  = build_result("t", passed=True, retries=1)
        assert scorer.score_test(r_flaky) > scorer.score_test(r_normal)

    def test_suite_score_empty(self):
        scorer = RiskScorer()
        result = scorer.score_suite([])
        assert result["total_risk"] == 0.0
        assert result["max_risk"] == 0.0

    def test_suite_score_multiple(self):
        scorer = RiskScorer()
        results = [
            build_result("t1", tags=["critical"]),
            build_result("t2", tags=["unit"]),
        ]
        suite = scorer.score_suite(results)
        assert suite["total_risk"] > 0
        assert suite["high_risk_count"] >= 1


# ──────────────────────────────────────────────────────────────
# QualityGateEngine
# ──────────────────────────────────────────────────────────────

class TestQualityGateEngine:
    def _passing_results(self, n=5):
        return [build_result(f"t{i}", passed=True, duration_ms=100.0) for i in range(n)]

    def test_all_pass_returns_pass(self):
        engine = QualityGateEngine()
        status, violations = engine.evaluate(self._passing_results())
        assert status == GateStatus.PASS
        assert violations == []

    def test_empty_results_returns_warn(self):
        engine = QualityGateEngine()
        status, _ = engine.evaluate([])
        assert status == GateStatus.WARN

    def test_low_pass_rate_fails(self):
        engine = QualityGateEngine(QualityGateConfig(min_pass_rate=0.95))
        results = [build_result(f"t{i}", passed=(i < 8)) for i in range(10)]
        status, violations = engine.evaluate(results)
        assert status == GateStatus.FAIL
        assert any("Pass rate" in v for v in violations)

    def test_high_flakiness_fails(self):
        engine = QualityGateEngine(QualityGateConfig(max_flaky_rate=0.05))
        results = [build_result(f"t{i}", passed=True, retries=1) for i in range(5)]
        results += [build_result(f"t{i+5}", passed=True) for i in range(5)]
        status, violations = engine.evaluate(results)
        assert status == GateStatus.FAIL

    def test_slow_avg_duration_fails(self):
        engine = QualityGateEngine(QualityGateConfig(max_avg_duration_ms=1000))
        results = [build_result(f"t{i}", passed=True, duration_ms=5000.0) for i in range(5)]
        status, violations = engine.evaluate(results)
        assert status == GateStatus.FAIL
        assert any("duration" in v for v in violations)

    def test_new_failures_gate(self):
        engine = QualityGateEngine(QualityGateConfig(max_new_failures=0))
        results = [build_result("t1", passed=False)]
        baseline: list = []
        status, violations = engine.evaluate(results, baseline_failures=baseline)
        assert status == GateStatus.FAIL
        assert any("failure" in v.lower() for v in violations)

    def test_baseline_failure_not_counted_as_new(self):
        engine = QualityGateEngine(QualityGateConfig(max_new_failures=0, min_pass_rate=0.0))
        r = build_result("t1", passed=False)
        status, violations = engine.evaluate([r], baseline_failures=[r.test_id])
        # no new failures — only pass rate gate may trigger
        assert not any("new failure" in v.lower() for v in violations)

    def test_coverage_gate(self):
        engine = QualityGateEngine(
            QualityGateConfig(require_coverage=True, min_coverage_pct=80.0)
        )
        results = self._passing_results()
        status, violations = engine.evaluate(results, coverage_pct=70.0)
        assert status == GateStatus.FAIL
        assert any("Coverage" in v for v in violations)

    def test_coverage_gate_pass(self):
        engine = QualityGateEngine(
            QualityGateConfig(require_coverage=True, min_coverage_pct=80.0)
        )
        results = self._passing_results()
        status, _ = engine.evaluate(results, coverage_pct=85.0)
        assert status == GateStatus.PASS

    def test_classify_failure_timeout(self):
        engine = QualityGateEngine()
        cat = engine.classify_failure("Operation timed out after 30s")
        assert cat == FailureCategory.TIMEOUT

    def test_classify_failure_assertion(self):
        engine = QualityGateEngine()
        cat = engine.classify_failure("AssertionError: expected True, got False")
        assert cat == FailureCategory.ASSERTION

    def test_classify_failure_infrastructure(self):
        engine = QualityGateEngine()
        cat = engine.classify_failure("connection refused: socket error")
        assert cat == FailureCategory.INFRASTRUCTURE

    def test_classify_failure_dependency(self):
        engine = QualityGateEngine()
        cat = engine.classify_failure("ModuleNotFoundError: dependency not found")
        assert cat == FailureCategory.DEPENDENCY

    def test_classify_failure_unknown(self):
        engine = QualityGateEngine()
        cat = engine.classify_failure("something completely unexpected")
        assert cat == FailureCategory.UNKNOWN

    def test_gate_report_keys(self):
        engine = QualityGateEngine()
        results = self._passing_results()
        report = engine.gate_report(results, coverage_pct=90.0)
        assert "gate_status" in report
        assert "summary" in report
        assert "flakiness" in report
        assert "risk" in report
        assert "violations" in report

    def test_gate_report_pass_status(self):
        engine = QualityGateEngine()
        results = self._passing_results()
        report = engine.gate_report(results, coverage_pct=90.0)
        assert report["gate_status"] == "pass"

    def test_gate_report_failure_categories_counted(self):
        engine = QualityGateEngine()
        results = [
            build_result("t1", passed=False,
                         failure_category=FailureCategory.ASSERTION,
                         error_message="assert fail"),
        ]
        report = engine.gate_report(results)
        assert "assertion" in report["failure_categories"]
