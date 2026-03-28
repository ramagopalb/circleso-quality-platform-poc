"""
test_orchestrator.py

Smart test orchestration layer for Circle.so quality platform.
Handles test selection, prioritisation, caching, and parallelisation planning.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set


class SelectionStrategy(Enum):
    ALL = "all"
    CHANGED = "changed"
    RISK_BASED = "risk_based"
    FAILED_FIRST = "failed_first"
    SMOKE_ONLY = "smoke_only"


@dataclass
class TestNode:
    test_id: str
    name: str
    file_path: str
    tags: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    avg_duration_ms: float = 100.0
    last_failed: bool = False
    flakiness_rate: float = 0.0

    def has_tag(self, tag: str) -> bool:
        return tag in self.tags

    @property
    def priority_score(self) -> float:
        """Higher score = run earlier."""
        score = 0.0
        if self.last_failed:
            score += 10.0
        if "critical" in self.tags:
            score += 5.0
        if "smoke" in self.tags:
            score += 3.0
        if self.flakiness_rate > 0.1:
            score += 2.0
        # Faster tests get slight boost
        score += max(0, 1.0 - self.avg_duration_ms / 60000)
        return score


@dataclass
class CacheEntry:
    test_id: str
    content_hash: str
    passed: bool
    cached_at: float = field(default_factory=time.time)
    ttl_seconds: float = 300.0

    @property
    def is_valid(self) -> bool:
        return (time.time() - self.cached_at) < self.ttl_seconds


class TestCache:
    """Content-hash based test result cache."""

    def __init__(self) -> None:
        self._cache: Dict[str, CacheEntry] = {}

    def _key(self, test_id: str, content_hash: str) -> str:
        return f"{test_id}:{content_hash}"

    def put(self, test_id: str, content_hash: str, passed: bool, ttl: float = 300.0) -> None:
        key = self._key(test_id, content_hash)
        self._cache[key] = CacheEntry(
            test_id=test_id,
            content_hash=content_hash,
            passed=passed,
            ttl_seconds=ttl,
        )

    def get(self, test_id: str, content_hash: str) -> Optional[CacheEntry]:
        key = self._key(test_id, content_hash)
        entry = self._cache.get(key)
        if entry and entry.is_valid:
            return entry
        return None

    def invalidate(self, test_id: str) -> None:
        keys_to_remove = [k for k in self._cache if k.startswith(f"{test_id}:")]
        for k in keys_to_remove:
            del self._cache[k]

    def size(self) -> int:
        return len(self._cache)

    def valid_entries(self) -> int:
        return sum(1 for e in self._cache.values() if e.is_valid)

    def clear(self) -> None:
        self._cache.clear()


@dataclass
class ShardPlan:
    shard_index: int
    total_shards: int
    test_ids: List[str]
    estimated_duration_ms: float

    def __repr__(self) -> str:
        return (
            f"ShardPlan(shard={self.shard_index}/{self.total_shards}, "
            f"tests={len(self.test_ids)}, est={self.estimated_duration_ms:.0f}ms)"
        )


class TestOrchestrator:
    """
    Orchestrates test execution: selection, caching, prioritisation,
    and shard-based parallelisation planning.
    """

    def __init__(self) -> None:
        self.cache = TestCache()
        self._registry: Dict[str, TestNode] = {}
        self._failed_ids: Set[str] = set()

    def register(self, node: TestNode) -> None:
        self._registry[node.test_id] = node

    def mark_failed(self, test_id: str) -> None:
        self._failed_ids.add(test_id)
        if test_id in self._registry:
            self._registry[test_id].last_failed = True

    def select(
        self,
        strategy: SelectionStrategy,
        changed_files: Optional[List[str]] = None,
        tag_filter: Optional[List[str]] = None,
    ) -> List[TestNode]:
        nodes = list(self._registry.values())

        # Filter by tags if specified
        if tag_filter:
            nodes = [n for n in nodes if any(t in n.tags for t in tag_filter)]

        if strategy == SelectionStrategy.ALL:
            selected = nodes
        elif strategy == SelectionStrategy.SMOKE_ONLY:
            selected = [n for n in nodes if "smoke" in n.tags]
        elif strategy == SelectionStrategy.FAILED_FIRST:
            failed = [n for n in nodes if n.last_failed]
            rest = [n for n in nodes if not n.last_failed]
            selected = failed + rest
        elif strategy == SelectionStrategy.RISK_BASED:
            selected = sorted(nodes, key=lambda n: n.priority_score, reverse=True)
        elif strategy == SelectionStrategy.CHANGED:
            if not changed_files:
                selected = nodes
            else:
                changed_set = set(changed_files)
                selected = [n for n in nodes if n.file_path in changed_set]
        else:
            selected = nodes

        return selected

    def filter_cached(
        self, nodes: List[TestNode], content_hash_map: Dict[str, str]
    ) -> tuple[List[TestNode], List[str]]:
        """
        Split nodes into (needs_run, cached_pass_ids).
        """
        needs_run: List[TestNode] = []
        cached_ids: List[str] = []

        for node in nodes:
            ch = content_hash_map.get(node.test_id, "")
            entry = self.cache.get(node.test_id, ch)
            if entry and entry.passed:
                cached_ids.append(node.test_id)
            else:
                needs_run.append(node)

        return needs_run, cached_ids

    def plan_shards(self, nodes: List[TestNode], num_shards: int) -> List[ShardPlan]:
        """
        Distribute tests across shards to balance estimated durations.
        Uses greedy bin-packing.
        """
        if num_shards <= 0:
            raise ValueError("num_shards must be >= 1")

        sorted_nodes = sorted(nodes, key=lambda n: n.avg_duration_ms, reverse=True)
        shards: List[List[TestNode]] = [[] for _ in range(num_shards)]
        shard_durations = [0.0] * num_shards

        for node in sorted_nodes:
            min_idx = shard_durations.index(min(shard_durations))
            shards[min_idx].append(node)
            shard_durations[min_idx] += node.avg_duration_ms

        return [
            ShardPlan(
                shard_index=i,
                total_shards=num_shards,
                test_ids=[n.test_id for n in shards[i]],
                estimated_duration_ms=shard_durations[i],
            )
            for i in range(num_shards)
        ]

    def topological_sort(self, nodes: List[TestNode]) -> List[TestNode]:
        """
        Sort nodes respecting dependency order (dependencies run first).
        Raises ValueError on circular dependency.
        """
        node_map = {n.test_id: n for n in nodes}
        visited: Set[str] = set()
        in_stack: Set[str] = set()
        result: List[TestNode] = []

        def visit(tid: str) -> None:
            if tid in in_stack:
                raise ValueError(f"Circular dependency detected at: {tid}")
            if tid in visited:
                return
            in_stack.add(tid)
            node = node_map.get(tid)
            if node:
                for dep in node.dependencies:
                    if dep in node_map:
                        visit(dep)
                visited.add(tid)
                in_stack.discard(tid)
                result.append(node)

        for n in nodes:
            visit(n.test_id)

        return result

    def stats(self) -> dict:
        nodes = list(self._registry.values())
        return {
            "total_registered": len(nodes),
            "total_failed_last_run": len(self._failed_ids),
            "cache_size": self.cache.size(),
            "cache_valid": self.cache.valid_entries(),
            "avg_duration_ms": (
                sum(n.avg_duration_ms for n in nodes) / len(nodes) if nodes else 0
            ),
        }


def file_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()[:16]
