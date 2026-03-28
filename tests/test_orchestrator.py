"""
Tests for test_orchestrator.py
"""
import pytest
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orchestrator import (
    SelectionStrategy,
    TestNode,
    TestCache,
    CacheEntry,
    ShardPlan,
    TestOrchestrator,
    file_content_hash,
)


def make_node(name: str, tags=None, deps=None, duration=100.0, last_failed=False, flakiness=0.0):
    return TestNode(
        test_id=f"id_{name}",
        name=name,
        file_path=f"tests/{name}.py",
        tags=tags or [],
        dependencies=deps or [],
        avg_duration_ms=duration,
        last_failed=last_failed,
        flakiness_rate=flakiness,
    )


# ──────────────────────────────────────────────────────────────
# TestNode
# ──────────────────────────────────────────────────────────────

class TestTestNode:
    def test_has_tag_true(self):
        n = make_node("a", tags=["smoke"])
        assert n.has_tag("smoke") is True

    def test_has_tag_false(self):
        n = make_node("a", tags=["unit"])
        assert n.has_tag("smoke") is False

    def test_priority_score_failed_higher(self):
        normal = make_node("a")
        failed = make_node("b", last_failed=True)
        assert failed.priority_score > normal.priority_score

    def test_priority_score_critical_tag(self):
        normal = make_node("a")
        critical = make_node("b", tags=["critical"])
        assert critical.priority_score > normal.priority_score

    def test_priority_score_smoke_tag(self):
        normal = make_node("a")
        smoke = make_node("b", tags=["smoke"])
        assert smoke.priority_score > normal.priority_score

    def test_priority_score_flaky_contributes(self):
        normal = make_node("a")
        flaky = make_node("b", flakiness=0.2)
        assert flaky.priority_score > normal.priority_score

    def test_faster_test_slight_boost(self):
        fast = make_node("fast", duration=100.0)
        slow = make_node("slow", duration=50000.0)
        assert fast.priority_score >= slow.priority_score


# ──────────────────────────────────────────────────────────────
# TestCache
# ──────────────────────────────────────────────────────────────

class TestTestCache:
    def test_put_and_get_valid(self):
        cache = TestCache()
        cache.put("t1", "hash1", True, ttl=60.0)
        entry = cache.get("t1", "hash1")
        assert entry is not None
        assert entry.passed is True

    def test_get_wrong_hash_returns_none(self):
        cache = TestCache()
        cache.put("t1", "hash1", True)
        assert cache.get("t1", "wronghash") is None

    def test_get_expired_returns_none(self):
        cache = TestCache()
        cache.put("t1", "hash1", True, ttl=0.0)
        time.sleep(0.01)
        assert cache.get("t1", "hash1") is None

    def test_invalidate_removes_entries(self):
        cache = TestCache()
        cache.put("t1", "hash1", True)
        cache.put("t1", "hash2", True)
        cache.invalidate("t1")
        assert cache.size() == 0

    def test_size_increments(self):
        cache = TestCache()
        assert cache.size() == 0
        cache.put("t1", "h1", True)
        assert cache.size() == 1
        cache.put("t2", "h2", True)
        assert cache.size() == 2

    def test_clear_empties_cache(self):
        cache = TestCache()
        cache.put("t1", "h1", True)
        cache.clear()
        assert cache.size() == 0

    def test_valid_entries_counts_valid(self):
        cache = TestCache()
        cache.put("t1", "h1", True, ttl=60.0)
        cache.put("t2", "h2", True, ttl=0.0)
        time.sleep(0.01)
        assert cache.valid_entries() == 1


# ──────────────────────────────────────────────────────────────
# TestOrchestrator - selection
# ──────────────────────────────────────────────────────────────

class TestOrchestratorSelection:
    def _setup(self):
        orch = TestOrchestrator()
        for name, tags in [
            ("t1", ["smoke", "critical"]),
            ("t2", ["unit"]),
            ("t3", ["smoke"]),
            ("t4", ["api"]),
        ]:
            orch.register(make_node(name, tags=tags))
        return orch

    def test_select_all_returns_all(self):
        orch = self._setup()
        result = orch.select(SelectionStrategy.ALL)
        assert len(result) == 4

    def test_select_smoke_only(self):
        orch = self._setup()
        result = orch.select(SelectionStrategy.SMOKE_ONLY)
        assert all("smoke" in n.tags for n in result)
        assert len(result) == 2

    def test_select_failed_first_ordering(self):
        orch = self._setup()
        orch.mark_failed("id_t2")
        result = orch.select(SelectionStrategy.FAILED_FIRST)
        assert result[0].test_id == "id_t2"

    def test_select_risk_based_sorted(self):
        orch = self._setup()
        result = orch.select(SelectionStrategy.RISK_BASED)
        scores = [n.priority_score for n in result]
        assert scores == sorted(scores, reverse=True)

    def test_select_changed_filters_by_file(self):
        orch = self._setup()
        changed = ["tests/t1.py", "tests/t3.py"]
        result = orch.select(SelectionStrategy.CHANGED, changed_files=changed)
        assert len(result) == 2
        assert all(n.file_path in changed for n in result)

    def test_select_changed_no_files_returns_all(self):
        orch = self._setup()
        result = orch.select(SelectionStrategy.CHANGED, changed_files=None)
        assert len(result) == 4

    def test_select_tag_filter(self):
        orch = self._setup()
        result = orch.select(SelectionStrategy.ALL, tag_filter=["api"])
        assert len(result) == 1
        assert result[0].name == "t4"

    def test_mark_failed_sets_last_failed(self):
        orch = self._setup()
        orch.mark_failed("id_t1")
        node = orch._registry["id_t1"]
        assert node.last_failed is True


# ──────────────────────────────────────────────────────────────
# TestOrchestrator - cache filtering
# ──────────────────────────────────────────────────────────────

class TestOrchestratorCacheFilter:
    def test_cached_nodes_excluded_from_run(self):
        orch = TestOrchestrator()
        n1 = make_node("t1")
        n2 = make_node("t2")
        orch.register(n1)
        orch.register(n2)
        orch.cache.put(n1.test_id, "hash1", passed=True, ttl=60.0)

        nodes = [n1, n2]
        needs_run, cached = orch.filter_cached(nodes, {n1.test_id: "hash1", n2.test_id: "hash2"})
        assert n1 not in needs_run
        assert n1.test_id in cached
        assert n2 in needs_run

    def test_failed_cached_not_skipped(self):
        orch = TestOrchestrator()
        n = make_node("t1")
        orch.cache.put(n.test_id, "hash1", passed=False, ttl=60.0)
        needs_run, cached = orch.filter_cached([n], {n.test_id: "hash1"})
        assert n in needs_run
        assert n.test_id not in cached


# ──────────────────────────────────────────────────────────────
# TestOrchestrator - sharding
# ──────────────────────────────────────────────────────────────

class TestOrchestratorSharding:
    def _nodes(self, n=6):
        return [make_node(f"t{i}", duration=float((i + 1) * 100)) for i in range(n)]

    def test_shard_count_matches(self):
        orch = TestOrchestrator()
        plans = orch.plan_shards(self._nodes(6), num_shards=3)
        assert len(plans) == 3

    def test_all_tests_covered(self):
        orch = TestOrchestrator()
        nodes = self._nodes(6)
        plans = orch.plan_shards(nodes, num_shards=3)
        all_ids = {tid for p in plans for tid in p.test_ids}
        assert all_ids == {n.test_id for n in nodes}

    def test_single_shard(self):
        orch = TestOrchestrator()
        nodes = self._nodes(4)
        plans = orch.plan_shards(nodes, num_shards=1)
        assert len(plans[0].test_ids) == 4

    def test_invalid_shard_count_raises(self):
        orch = TestOrchestrator()
        with pytest.raises(ValueError):
            orch.plan_shards(self._nodes(3), num_shards=0)

    def test_shard_plan_repr(self):
        sp = ShardPlan(shard_index=0, total_shards=3, test_ids=["a", "b"], estimated_duration_ms=500.0)
        assert "0/3" in repr(sp)


# ──────────────────────────────────────────────────────────────
# TestOrchestrator - topological sort
# ──────────────────────────────────────────────────────────────

class TestTopologicalSort:
    def test_no_deps_preserves_order(self):
        orch = TestOrchestrator()
        nodes = [make_node(f"t{i}") for i in range(3)]
        sorted_nodes = orch.topological_sort(nodes)
        assert len(sorted_nodes) == 3

    def test_dependency_runs_first(self):
        orch = TestOrchestrator()
        n1 = make_node("t1")
        n2 = make_node("t2", deps=["id_t1"])
        sorted_nodes = orch.topological_sort([n2, n1])
        ids = [n.test_id for n in sorted_nodes]
        assert ids.index("id_t1") < ids.index("id_t2")

    def test_circular_dependency_raises(self):
        orch = TestOrchestrator()
        n1 = make_node("t1", deps=["id_t2"])
        n2 = make_node("t2", deps=["id_t1"])
        with pytest.raises(ValueError, match="Circular"):
            orch.topological_sort([n1, n2])

    def test_stats_keys(self):
        orch = TestOrchestrator()
        orch.register(make_node("t1"))
        stats = orch.stats()
        assert "total_registered" in stats
        assert "cache_size" in stats


# ──────────────────────────────────────────────────────────────
# file_content_hash
# ──────────────────────────────────────────────────────────────

class TestFileContentHash:
    def test_same_content_same_hash(self):
        assert file_content_hash("hello") == file_content_hash("hello")

    def test_different_content_different_hash(self):
        assert file_content_hash("abc") != file_content_hash("xyz")

    def test_hash_length(self):
        assert len(file_content_hash("test content")) == 16
