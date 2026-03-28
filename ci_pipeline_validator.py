"""
ci_pipeline_validator.py

CI/CD pipeline definition validator and quality guardrail enforcer
for Circle.so's Buildkite/GitHub Actions quality platform.

Validates pipeline definitions for:
- Required quality gate steps
- Security scanning gates
- Test coverage gates
- Naming conventions and structure
- Forbidden patterns
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set


class Severity(Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass
class ValidationIssue:
    rule_id: str
    severity: Severity
    message: str
    location: Optional[str] = None

    def __repr__(self) -> str:
        loc = f" [{self.location}]" if self.location else ""
        return f"[{self.severity.value.upper()}] {self.rule_id}{loc}: {self.message}"


@dataclass
class PipelineStep:
    name: str
    command: Optional[str] = None
    depends_on: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    timeout_minutes: Optional[int] = None
    retry_count: int = 0
    allow_failure: bool = False
    env: Dict[str, str] = field(default_factory=dict)

    def has_tag(self, tag: str) -> bool:
        return tag in self.tags


@dataclass
class PipelineDefinition:
    name: str
    steps: List[PipelineStep] = field(default_factory=list)
    env: Dict[str, str] = field(default_factory=dict)
    metadata: Dict[str, str] = field(default_factory=dict)

    def step_names(self) -> List[str]:
        return [s.name for s in self.steps]

    def find_step(self, name: str) -> Optional[PipelineStep]:
        for s in self.steps:
            if s.name == name:
                return s
        return None

    def steps_with_tag(self, tag: str) -> List[PipelineStep]:
        return [s for s in self.steps if s.has_tag(tag)]


class NamingConventionValidator:
    """Validates pipeline and step naming conventions."""

    STEP_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
    PIPELINE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,127}$")

    def validate_step_name(self, name: str) -> Optional[ValidationIssue]:
        if not self.STEP_PATTERN.match(name):
            return ValidationIssue(
                rule_id="NAMING_001",
                severity=Severity.WARNING,
                message=f"Step name '{name}' should be lowercase alphanumeric with hyphens/underscores",
                location=f"step:{name}",
            )
        return None

    def validate_pipeline_name(self, name: str) -> Optional[ValidationIssue]:
        if not self.PIPELINE_PATTERN.match(name):
            return ValidationIssue(
                rule_id="NAMING_002",
                severity=Severity.WARNING,
                message=f"Pipeline name '{name}' should be lowercase alphanumeric with hyphens/underscores",
                location=f"pipeline:{name}",
            )
        return None

    def check_forbidden_patterns(self, step: PipelineStep) -> List[ValidationIssue]:
        issues: List[ValidationIssue] = []
        cmd = step.command or ""
        forbidden = [
            ("--no-verify", "GUARD_001", "Bypasses git hooks"),
            ("|| true", "GUARD_002", "Silences step failure — use allow_failure flag instead"),
            ("2>/dev/null", "GUARD_003", "Suppresses stderr — may hide errors"),
            ("rm -rf /", "GUARD_004", "Dangerous recursive delete from root"),
            ("| bash", "GUARD_005", "Piping to bash is a security risk"),
        ]
        for pattern, rule_id, msg in forbidden:
            if pattern in cmd:
                issues.append(ValidationIssue(
                    rule_id=rule_id,
                    severity=Severity.ERROR,
                    message=msg,
                    location=f"step:{step.name}",
                ))
        return issues


class QualityGateGuardrail:
    """Enforces required quality gate steps in pipelines."""

    REQUIRED_GATES: List[dict] = [
        {
            "rule_id": "GATE_001",
            "description": "Security scan gate",
            "required_tags": ["security", "scan"],
            "severity": Severity.ERROR,
        },
        {
            "rule_id": "GATE_002",
            "description": "Test execution gate",
            "required_tags": ["test"],
            "severity": Severity.ERROR,
        },
        {
            "rule_id": "GATE_003",
            "description": "Coverage gate",
            "required_tags": ["coverage"],
            "severity": Severity.WARNING,
        },
        {
            "rule_id": "GATE_004",
            "description": "Lint/static analysis gate",
            "required_tags": ["lint", "static-analysis"],
            "severity": Severity.WARNING,
        },
    ]

    def validate(self, pipeline: PipelineDefinition) -> List[ValidationIssue]:
        issues: List[ValidationIssue] = []
        for gate in self.REQUIRED_GATES:
            required_tags: List[str] = gate["required_tags"]
            found = any(
                any(s.has_tag(tag) for tag in required_tags)
                for s in pipeline.steps
            )
            if not found:
                issues.append(ValidationIssue(
                    rule_id=gate["rule_id"],
                    severity=gate["severity"],
                    message=f"Missing required gate: {gate['description']} "
                            f"(expected tag(s): {required_tags})",
                    location=f"pipeline:{pipeline.name}",
                ))
        return issues


class TimeoutGuardrail:
    """Ensures all steps have timeouts configured."""

    DEFAULT_MAX_MINUTES = 60

    def validate(
        self,
        pipeline: PipelineDefinition,
        max_minutes: int = DEFAULT_MAX_MINUTES,
    ) -> List[ValidationIssue]:
        issues: List[ValidationIssue] = []
        for step in pipeline.steps:
            if step.timeout_minutes is None:
                issues.append(ValidationIssue(
                    rule_id="TIMEOUT_001",
                    severity=Severity.WARNING,
                    message=f"Step '{step.name}' has no timeout configured",
                    location=f"step:{step.name}",
                ))
            elif step.timeout_minutes > max_minutes:
                issues.append(ValidationIssue(
                    rule_id="TIMEOUT_002",
                    severity=Severity.WARNING,
                    message=(
                        f"Step '{step.name}' timeout {step.timeout_minutes}m "
                        f"exceeds recommended max {max_minutes}m"
                    ),
                    location=f"step:{step.name}",
                ))
        return issues


class DependencyValidator:
    """Validates step dependency references are valid."""

    def validate(self, pipeline: PipelineDefinition) -> List[ValidationIssue]:
        issues: List[ValidationIssue] = []
        names: Set[str] = set(pipeline.step_names())
        for step in pipeline.steps:
            for dep in step.depends_on:
                if dep not in names:
                    issues.append(ValidationIssue(
                        rule_id="DEP_001",
                        severity=Severity.ERROR,
                        message=f"Step '{step.name}' depends on unknown step '{dep}'",
                        location=f"step:{step.name}",
                    ))
        return issues


class PipelineValidator:
    """
    Full pipeline validator composing all guardrails.
    """

    def __init__(self) -> None:
        self.naming = NamingConventionValidator()
        self.gates = QualityGateGuardrail()
        self.timeouts = TimeoutGuardrail()
        self.deps = DependencyValidator()

    def validate(self, pipeline: PipelineDefinition) -> List[ValidationIssue]:
        issues: List[ValidationIssue] = []

        # Pipeline-level naming
        issue = self.naming.validate_pipeline_name(pipeline.name)
        if issue:
            issues.append(issue)

        # Step-level checks
        for step in pipeline.steps:
            issue = self.naming.validate_step_name(step.name)
            if issue:
                issues.append(issue)
            issues.extend(self.naming.check_forbidden_patterns(step))

        # Gate guardrails
        issues.extend(self.gates.validate(pipeline))

        # Timeout guardrails
        issues.extend(self.timeouts.validate(pipeline))

        # Dependency integrity
        issues.extend(self.deps.validate(pipeline))

        return issues

    def is_valid(self, pipeline: PipelineDefinition) -> bool:
        issues = self.validate(pipeline)
        return not any(i.severity == Severity.ERROR for i in issues)

    def summary(self, issues: List[ValidationIssue]) -> dict:
        errors = [i for i in issues if i.severity == Severity.ERROR]
        warnings = [i for i in issues if i.severity == Severity.WARNING]
        infos = [i for i in issues if i.severity == Severity.INFO]
        return {
            "total_issues": len(issues),
            "errors": len(errors),
            "warnings": len(warnings),
            "infos": len(infos),
            "passed": len(errors) == 0,
            "error_rules": [i.rule_id for i in errors],
        }


def make_pipeline(name: str, steps: Optional[List[dict]] = None) -> PipelineDefinition:
    """Helper to build a PipelineDefinition from dicts."""
    pipeline = PipelineDefinition(name=name)
    for s in (steps or []):
        pipeline.steps.append(PipelineStep(
            name=s.get("name", "unnamed"),
            command=s.get("command"),
            depends_on=s.get("depends_on", []),
            tags=s.get("tags", []),
            timeout_minutes=s.get("timeout_minutes"),
            retry_count=s.get("retry_count", 0),
            allow_failure=s.get("allow_failure", False),
            env=s.get("env", {}),
        ))
    return pipeline
