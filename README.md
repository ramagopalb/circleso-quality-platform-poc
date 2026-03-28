# Circle.so Quality Platform POC

**Role:** Senior Quality Platform Engineer
**Company:** Circle.so
**GitHub:** https://github.com/ramagopalb/circleso-quality-platform-poc

## Overview

A Python-based quality platform demonstrating key capabilities required for the Circle.so Senior Quality Platform Engineer role:

- **CI/CD Quality Gate Engine** — smart pass/fail enforcement with flakiness tracking, risk scoring, and failure classification
- **Test Orchestration Layer** — smart test selection (risk-based, changed files, smoke-only), content-hash caching, shard-based parallelisation, topological dependency sorting
- **Quality Intelligence & Metrics** — SLO/SLI tracking, release confidence scoring, Prometheus-compatible metrics export
- **CI Pipeline Validator** — guardrail enforcement for Buildkite/GitHub Actions pipeline definitions (quality gates, naming conventions, security patterns, dependency integrity)

## Modules

| Module | Purpose |
|--------|---------|
| `quality_gate_engine.py` | CI quality gate enforcement, flakiness tracking, risk scoring |
| `test_orchestrator.py` | Smart test selection, caching, sharding, dependency sort |
| `quality_metrics.py` | SLO/SLI tracking, release confidence, Prometheus export |
| `ci_pipeline_validator.py` | Pipeline definition validation and guardrail enforcement |

## Test Suite

```
tests/
  test_quality_gate_engine.py   — 27+ tests
  test_orchestrator.py          — 25+ tests
  test_quality_metrics.py       — 24+ tests
  test_ci_pipeline_validator.py — 25+ tests
```

**Total: 80+ passing tests** across 4 test files. No `tests/__init__.py` (avoids pytest-asyncio issues).

## Running Tests

```bash
pip install pytest
pytest tests/ -v
```

## Stack

- Python 3.9+
- pytest
- Standard library only (no external runtime dependencies)

## Relevance to Circle.so Role

- **Quality frameworks & pipelines:** `quality_gate_engine.py` implements configurable quality gates with pass/fail enforcement
- **Test orchestration:** `test_orchestrator.py` covers smart selection, caching, and parallelisation planning
- **Quality telemetry:** `quality_metrics.py` exports Prometheus metrics, tracks SLOs, and generates release confidence scores
- **Guardrails & governance:** `ci_pipeline_validator.py` enforces naming conventions, required gate steps, timeouts, and security patterns
- **Shift-left thinking:** All modules designed around catching issues early in the developer workflow
