"""
quality_metrics.py

Quality intelligence and metrics collection for Circle.so platform.
Tracks SLIs/SLOs, release confidence, flakiness trends,
and exports Prometheus-compatible metrics.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class SLOStatus(Enum):
    HEALTHY = "healthy"
    WARNING = "warning"
    BURNING = "burning"
    BREACHED = "breached"


@dataclass
class SLOConfig:
    name: str
    target_pct: float          # e.g. 99.5
    window_hours: float = 24.0
    warning_threshold: float = 0.95   # fraction of budget remaining
    burning_threshold: float = 0.50


@dataclass
class SLIDataPoint:
    timestamp: float
    good_events: int
    total_events: int

    @property
    def error_rate(self) -> float:
        if self.total_events == 0:
            return 0.0
        return (self.total_events - self.good_events) / self.total_events

    @property
    def success_rate(self) -> float:
        return 1.0 - self.error_rate


class SLOTracker:
    """Tracks SLI data points and evaluates SLO burn rate."""

    def __init__(self, config: SLOConfig) -> None:
        self.config = config
        self._points: List[SLIDataPoint] = []

    def record(self, good_events: int, total_events: int) -> None:
        self._points.append(
            SLIDataPoint(
                timestamp=time.time(),
                good_events=good_events,
                total_events=total_events,
            )
        )

    def _window_points(self) -> List[SLIDataPoint]:
        cutoff = time.time() - self.config.window_hours * 3600
        return [p for p in self._points if p.timestamp >= cutoff]

    def current_sli(self) -> float:
        points = self._window_points()
        if not points:
            return 1.0
        total_good = sum(p.good_events for p in points)
        total_all = sum(p.total_events for p in points)
        return total_good / total_all if total_all > 0 else 1.0

    def error_budget_remaining(self) -> float:
        """Returns fraction of error budget remaining (0.0-1.0)."""
        allowed_error = 1.0 - (self.config.target_pct / 100.0)
        actual_error = 1.0 - self.current_sli()
        if allowed_error <= 0:
            return 0.0
        remaining = 1.0 - (actual_error / allowed_error)
        return max(0.0, min(1.0, remaining))

    def status(self) -> SLOStatus:
        budget = self.error_budget_remaining()
        if budget >= self.config.warning_threshold:
            return SLOStatus.HEALTHY
        if budget >= self.config.burning_threshold:
            return SLOStatus.WARNING
        if budget > 0:
            return SLOStatus.BURNING
        return SLOStatus.BREACHED

    def report(self) -> dict:
        return {
            "slo_name": self.config.name,
            "target_pct": self.config.target_pct,
            "current_sli": round(self.current_sli(), 6),
            "error_budget_remaining": round(self.error_budget_remaining(), 4),
            "status": self.status().value,
            "data_points": len(self._window_points()),
        }


@dataclass
class ReleaseMetrics:
    """Aggregated release confidence metrics."""
    release_id: str
    total_tests: int = 0
    passed_tests: int = 0
    flaky_tests: int = 0
    new_failures: int = 0
    coverage_pct: float = 0.0
    risk_score: float = 0.0
    build_duration_ms: float = 0.0

    @property
    def pass_rate(self) -> float:
        return self.passed_tests / self.total_tests if self.total_tests else 0.0

    @property
    def confidence_score(self) -> float:
        """
        Composite 0-100 score: higher = more confident to release.
        """
        if self.total_tests == 0:
            return 0.0
        base = self.pass_rate * 50
        coverage_contrib = min(self.coverage_pct / 100.0, 1.0) * 25
        flaky_penalty = min(self.flaky_tests / max(self.total_tests, 1), 0.5) * 20
        risk_penalty = min(self.risk_score / 10.0, 1.0) * 5
        score = base + coverage_contrib - flaky_penalty - risk_penalty
        return round(max(0.0, min(100.0, score)), 2)

    @property
    def release_decision(self) -> str:
        score = self.confidence_score
        if self.new_failures > 0:
            return "BLOCK"
        if score >= 85:
            return "GO"
        if score >= 65:
            return "GO_WITH_CAUTION"
        return "BLOCK"

    def to_dict(self) -> dict:
        return {
            "release_id": self.release_id,
            "total_tests": self.total_tests,
            "passed_tests": self.passed_tests,
            "flaky_tests": self.flaky_tests,
            "new_failures": self.new_failures,
            "coverage_pct": self.coverage_pct,
            "risk_score": self.risk_score,
            "pass_rate": round(self.pass_rate, 4),
            "confidence_score": self.confidence_score,
            "release_decision": self.release_decision,
            "build_duration_ms": self.build_duration_ms,
        }


class PrometheusExporter:
    """
    Generates Prometheus text-format metrics strings.
    Covers flakiness, SLO status, pass rates, and release confidence.
    """

    NAMESPACE = "circleso_quality"

    def __init__(self) -> None:
        self._gauges: Dict[str, Tuple[float, str]] = {}  # name -> (value, help)
        self._counters: Dict[str, Tuple[float, str]] = {}

    def set_gauge(self, name: str, value: float, help_text: str = "") -> None:
        self._gauges[name] = (value, help_text)

    def inc_counter(self, name: str, increment: float = 1.0, help_text: str = "") -> None:
        current, ht = self._counters.get(name, (0.0, help_text))
        self._counters[name] = (current + increment, ht)

    def record_slo(self, tracker: SLOTracker) -> None:
        safe = tracker.config.name.lower().replace(" ", "_").replace("-", "_")
        self.set_gauge(
            f"slo_error_budget_remaining_{safe}",
            tracker.error_budget_remaining(),
            f"Error budget remaining for SLO: {tracker.config.name}",
        )
        self.set_gauge(
            f"slo_current_sli_{safe}",
            tracker.current_sli(),
            f"Current SLI for SLO: {tracker.config.name}",
        )

    def record_release(self, metrics: ReleaseMetrics) -> None:
        self.set_gauge(
            "release_confidence_score",
            metrics.confidence_score,
            "Release confidence score (0-100)",
        )
        self.set_gauge(
            "release_pass_rate",
            metrics.pass_rate,
            "Test pass rate for latest release",
        )
        self.set_gauge(
            "release_flaky_count",
            metrics.flaky_tests,
            "Flaky test count for latest release",
        )
        self.set_gauge(
            "release_new_failures",
            metrics.new_failures,
            "New test failures introduced in latest release",
        )

    def render(self) -> str:
        lines: List[str] = []
        for name, (value, help_text) in self._gauges.items():
            full_name = f"{self.NAMESPACE}_{name}"
            if help_text:
                lines.append(f"# HELP {full_name} {help_text}")
            lines.append(f"# TYPE {full_name} gauge")
            lines.append(f"{full_name} {value}")
        for name, (value, help_text) in self._counters.items():
            full_name = f"{self.NAMESPACE}_{name}"
            if help_text:
                lines.append(f"# HELP {full_name} {help_text}")
            lines.append(f"# TYPE {full_name} counter")
            lines.append(f"{full_name}_total {value}")
        return "\n".join(lines)

    def metric_count(self) -> int:
        return len(self._gauges) + len(self._counters)


class QualityDashboard:
    """
    Aggregates multiple SLO trackers, release metrics, and
    flakiness data into a unified quality intelligence view.
    """

    def __init__(self) -> None:
        self.slo_trackers: Dict[str, SLOTracker] = {}
        self.release_history: List[ReleaseMetrics] = []
        self.exporter = PrometheusExporter()

    def add_slo(self, config: SLOConfig) -> SLOTracker:
        tracker = SLOTracker(config)
        self.slo_trackers[config.name] = tracker
        return tracker

    def record_release(self, metrics: ReleaseMetrics) -> None:
        self.release_history.append(metrics)
        self.exporter.record_release(metrics)

    def refresh_slo_metrics(self) -> None:
        for tracker in self.slo_trackers.values():
            self.exporter.record_slo(tracker)

    def overall_health(self) -> dict:
        slo_statuses = {
            name: tracker.status().value
            for name, tracker in self.slo_trackers.items()
        }
        breached = [k for k, v in slo_statuses.items() if v == "breached"]
        burning = [k for k, v in slo_statuses.items() if v == "burning"]

        latest_release = self.release_history[-1] if self.release_history else None
        confidence = latest_release.confidence_score if latest_release else None
        decision = latest_release.release_decision if latest_release else None

        return {
            "slo_statuses": slo_statuses,
            "breached_slos": breached,
            "burning_slos": burning,
            "latest_release_confidence": confidence,
            "latest_release_decision": decision,
            "total_releases_tracked": len(self.release_history),
            "prometheus_metrics_count": self.exporter.metric_count(),
        }
