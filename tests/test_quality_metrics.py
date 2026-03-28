"""
Tests for quality_metrics.py
"""
import pytest
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from quality_metrics import (
    SLOStatus,
    SLOConfig,
    SLIDataPoint,
    SLOTracker,
    ReleaseMetrics,
    PrometheusExporter,
    QualityDashboard,
)


# ──────────────────────────────────────────────────────────────
# SLIDataPoint
# ──────────────────────────────────────────────────────────────

class TestSLIDataPoint:
    def test_success_rate_all_good(self):
        dp = SLIDataPoint(timestamp=time.time(), good_events=100, total_events=100)
        assert dp.success_rate == 1.0
        assert dp.error_rate == 0.0

    def test_success_rate_partial(self):
        dp = SLIDataPoint(timestamp=time.time(), good_events=95, total_events=100)
        assert dp.success_rate == 0.95
        assert dp.error_rate == 0.05

    def test_zero_total_events(self):
        dp = SLIDataPoint(timestamp=time.time(), good_events=0, total_events=0)
        assert dp.error_rate == 0.0
        assert dp.success_rate == 1.0


# ──────────────────────────────────────────────────────────────
# SLOTracker
# ──────────────────────────────────────────────────────────────

class TestSLOTracker:
    def _tracker(self, target=99.5):
        cfg = SLOConfig(name="test_slo", target_pct=target)
        return SLOTracker(cfg)

    def test_initial_sli_is_one(self):
        tracker = self._tracker()
        assert tracker.current_sli() == 1.0

    def test_records_good_events(self):
        tracker = self._tracker()
        tracker.record(100, 100)
        assert tracker.current_sli() == 1.0

    def test_sli_with_errors(self):
        tracker = self._tracker()
        tracker.record(95, 100)
        assert abs(tracker.current_sli() - 0.95) < 1e-9

    def test_budget_full_when_no_errors(self):
        tracker = self._tracker(target=99.0)
        tracker.record(1000, 1000)
        assert tracker.error_budget_remaining() == 1.0

    def test_budget_decreases_with_errors(self):
        tracker = self._tracker(target=99.0)
        tracker.record(990, 1000)
        # actual error = 1%, allowed = 1%, budget used = 100%
        assert tracker.error_budget_remaining() == pytest.approx(0.0, abs=0.01)

    def test_status_healthy(self):
        tracker = self._tracker()
        tracker.record(1000, 1000)
        assert tracker.status() == SLOStatus.HEALTHY

    def test_status_breached(self):
        tracker = self._tracker(target=99.9)
        tracker.record(0, 1000)
        assert tracker.status() == SLOStatus.BREACHED

    def test_report_keys(self):
        tracker = self._tracker()
        tracker.record(100, 100)
        report = tracker.report()
        assert "slo_name" in report
        assert "current_sli" in report
        assert "error_budget_remaining" in report
        assert "status" in report

    def test_multiple_records_aggregate(self):
        tracker = self._tracker()
        tracker.record(100, 100)
        tracker.record(90, 100)
        # total: 190 good / 200 = 0.95
        assert abs(tracker.current_sli() - 0.95) < 1e-9


# ──────────────────────────────────────────────────────────────
# ReleaseMetrics
# ──────────────────────────────────────────────────────────────

class TestReleaseMetrics:
    def _metrics(self, passed=95, total=100, flaky=2, new_failures=0, coverage=85.0, risk=1.0):
        return ReleaseMetrics(
            release_id="r1",
            total_tests=total,
            passed_tests=passed,
            flaky_tests=flaky,
            new_failures=new_failures,
            coverage_pct=coverage,
            risk_score=risk,
        )

    def test_pass_rate(self):
        m = self._metrics(passed=95, total=100)
        assert m.pass_rate == 0.95

    def test_pass_rate_zero_total(self):
        m = ReleaseMetrics(release_id="r0")
        assert m.pass_rate == 0.0

    def test_confidence_score_high(self):
        m = self._metrics(passed=100, total=100, flaky=0, coverage=100.0, risk=0.0)
        assert m.confidence_score > 70

    def test_confidence_score_capped_at_100(self):
        m = self._metrics(passed=100, total=100, flaky=0, coverage=100.0, risk=0.0)
        assert m.confidence_score <= 100.0

    def test_confidence_score_floored_at_0(self):
        m = self._metrics(passed=0, total=100, flaky=50, coverage=0.0, risk=100.0)
        assert m.confidence_score >= 0.0

    def test_release_decision_go(self):
        m = self._metrics(passed=100, total=100, flaky=0, new_failures=0, coverage=100.0, risk=0.0)
        assert m.release_decision in ("GO", "GO_WITH_CAUTION")

    def test_release_decision_block_on_new_failures(self):
        m = self._metrics(new_failures=1)
        assert m.release_decision == "BLOCK"

    def test_to_dict_contains_decision(self):
        m = self._metrics()
        d = m.to_dict()
        assert "release_decision" in d
        assert "confidence_score" in d


# ──────────────────────────────────────────────────────────────
# PrometheusExporter
# ──────────────────────────────────────────────────────────────

class TestPrometheusExporter:
    def test_set_and_render_gauge(self):
        exp = PrometheusExporter()
        exp.set_gauge("test_pass_rate", 0.95, "Test pass rate")
        output = exp.render()
        assert "circleso_quality_test_pass_rate" in output
        assert "0.95" in output

    def test_inc_counter(self):
        exp = PrometheusExporter()
        exp.inc_counter("test_runs", 5.0, "Total test runs")
        output = exp.render()
        assert "circleso_quality_test_runs_total" in output
        assert "5.0" in output

    def test_counter_accumulates(self):
        exp = PrometheusExporter()
        exp.inc_counter("runs", 3.0)
        exp.inc_counter("runs", 2.0)
        output = exp.render()
        assert "5.0" in output

    def test_metric_count(self):
        exp = PrometheusExporter()
        exp.set_gauge("g1", 1.0)
        exp.set_gauge("g2", 2.0)
        exp.inc_counter("c1", 1.0)
        assert exp.metric_count() == 3

    def test_record_slo_adds_metrics(self):
        exp = PrometheusExporter()
        cfg = SLOConfig(name="ci_reliability", target_pct=99.5)
        tracker = SLOTracker(cfg)
        tracker.record(100, 100)
        exp.record_slo(tracker)
        output = exp.render()
        assert "ci_reliability" in output

    def test_record_release_adds_metrics(self):
        exp = PrometheusExporter()
        m = ReleaseMetrics(
            release_id="r1",
            total_tests=100,
            passed_tests=95,
            flaky_tests=2,
            new_failures=0,
            coverage_pct=88.0,
        )
        exp.record_release(m)
        output = exp.render()
        assert "release_confidence_score" in output
        assert "release_pass_rate" in output

    def test_help_text_included(self):
        exp = PrometheusExporter()
        exp.set_gauge("mygauge", 1.0, "My help text")
        output = exp.render()
        assert "# HELP" in output
        assert "My help text" in output

    def test_type_annotation_gauge(self):
        exp = PrometheusExporter()
        exp.set_gauge("g", 1.0, "help")
        output = exp.render()
        assert "# TYPE" in output
        assert "gauge" in output


# ──────────────────────────────────────────────────────────────
# QualityDashboard
# ──────────────────────────────────────────────────────────────

class TestQualityDashboard:
    def test_add_slo_registers_tracker(self):
        dash = QualityDashboard()
        tracker = dash.add_slo(SLOConfig(name="test_slo", target_pct=99.5))
        assert "test_slo" in dash.slo_trackers

    def test_record_release_appended(self):
        dash = QualityDashboard()
        m = ReleaseMetrics(release_id="r1", total_tests=100, passed_tests=95)
        dash.record_release(m)
        assert len(dash.release_history) == 1

    def test_overall_health_keys(self):
        dash = QualityDashboard()
        dash.add_slo(SLOConfig(name="slo1", target_pct=99.0))
        health = dash.overall_health()
        assert "slo_statuses" in health
        assert "latest_release_confidence" in health
        assert "latest_release_decision" in health

    def test_no_releases_confidence_none(self):
        dash = QualityDashboard()
        health = dash.overall_health()
        assert health["latest_release_confidence"] is None

    def test_refresh_slo_metrics_exports(self):
        dash = QualityDashboard()
        t = dash.add_slo(SLOConfig(name="slo2", target_pct=99.5))
        t.record(100, 100)
        dash.refresh_slo_metrics()
        assert dash.exporter.metric_count() > 0

    def test_breached_slos_listed(self):
        dash = QualityDashboard()
        t = dash.add_slo(SLOConfig(name="critical_slo", target_pct=99.9))
        t.record(0, 1000)  # complete failure
        health = dash.overall_health()
        assert "critical_slo" in health["breached_slos"]
