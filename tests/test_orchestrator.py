import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta

from src.models.models import (
    Node, Pod, PodSpec, ContainerSpec, ResourceRequirements,
    NodeResources, NodeStatus, PodPhase, RestartPolicy, AssetType
)
from src.scheduler.scheduler import Scheduler, SchedulingStrategy
from src.controlplane.store import ClusterStore


def make_node(node_id, cpu_used=0, mem_used=0, status=NodeStatus.READY):
    node = Node(
        node_id=node_id, hostname=f"host-{node_id}",
        address="127.0.0.1", port=8001, status=status,
    )
    node.resources = NodeResources(
        cpu_millicores_total=4000, cpu_millicores_used=cpu_used,
        memory_mb_total=8192, memory_mb_used=mem_used,
    )
    return node


def make_pod(cpu=100, mem=128, node_selector=None):
    spec = PodSpec(
        name="test-pod", namespace="default",
        containers=[ContainerSpec(
            name="app", image="nginx:latest",
            resources=ResourceRequirements(cpu_millicores=cpu, memory_mb=mem),
        )],
        node_selector=node_selector,
    )
    return Pod(pod_id="pod-test", spec=spec)


class TestNodeResources:
    def test_cpu_available(self):
        r = NodeResources(cpu_millicores_total=4000, cpu_millicores_used=1000)
        assert r.cpu_available == 3000

    def test_memory_available(self):
        r = NodeResources(memory_mb_total=8192, memory_mb_used=2048)
        assert r.memory_available == 6144

    def test_cpu_percent(self):
        r = NodeResources(cpu_millicores_total=4000, cpu_millicores_used=2000)
        assert r.cpu_percent == 50.0

    def test_memory_percent(self):
        r = NodeResources(memory_mb_total=8192, memory_mb_used=4096)
        assert r.memory_percent == 50.0


class TestNodeSchedulability:
    def test_ready_node_can_schedule_small_pod(self):
        node = make_node("n1")
        pod = make_pod(cpu=100, mem=128)
        assert node.can_schedule(pod)

    def test_not_ready_node_cannot_schedule(self):
        node = make_node("n1", status=NodeStatus.NOTREADY)
        pod = make_pod(cpu=100, mem=128)
        assert not node.can_schedule(pod)

    def test_node_rejects_pod_exceeding_cpu(self):
        node = make_node("n1", cpu_used=3900)
        pod = make_pod(cpu=200, mem=128)
        assert not node.can_schedule(pod)

    def test_node_rejects_pod_exceeding_memory(self):
        node = make_node("n1", mem_used=8000)
        pod = make_pod(cpu=100, mem=300)
        assert not node.can_schedule(pod)

    def test_node_accepts_pod_at_exact_limit(self):
        node = make_node("n1", cpu_used=3900, mem_used=8064)
        pod = make_pod(cpu=100, mem=128)
        assert node.can_schedule(pod)


class TestSchedulerLeastRequested:
    def _make_scheduler(self, nodes):
        store = MagicMock()
        store.ready_nodes.return_value = nodes
        store.assign_pod_to_node = MagicMock()
        sched = Scheduler(store, SchedulingStrategy.LEAST_REQUESTED)
        return sched, store

    def test_picks_least_loaded_node(self):
        n1 = make_node("n1", cpu_used=3000)  # 75% CPU
        n2 = make_node("n2", cpu_used=500)   # 12.5% CPU — should be picked
        sched, store = self._make_scheduler([n1, n2])
        pod = make_pod()
        result = sched.schedule(pod)
        assert result.node_id == "n2"

    def test_returns_none_when_no_nodes(self):
        sched, _ = self._make_scheduler([])
        assert sched.schedule(make_pod()) is None

    def test_returns_none_when_no_fitting_nodes(self):
        n1 = make_node("n1", cpu_used=3950)
        sched, _ = self._make_scheduler([n1])
        pod = make_pod(cpu=200)
        assert sched.schedule(pod) is None

    def test_node_selector_respected(self):
        n1 = make_node("n1")
        n2 = make_node("n2")
        sched, store = self._make_scheduler([n1, n2])
        pod = make_pod(node_selector="n1")
        result = sched.schedule(pod)
        assert result.node_id == "n1"


class TestSchedulerBinPacking:
    def test_picks_most_loaded_node(self):
        n1 = make_node("n1", cpu_used=3000)   # 75% — should be picked
        n2 = make_node("n2", cpu_used=500)    # 12.5%
        store = MagicMock()
        store.ready_nodes.return_value = [n1, n2]
        store.assign_pod_to_node = MagicMock()
        sched = Scheduler(store, SchedulingStrategy.BIN_PACKING)
        result = sched.schedule(make_pod())
        assert result.node_id == "n1"


class TestPodTotals:
    def test_single_container_totals(self):
        pod = make_pod(cpu=250, mem=512)
        assert pod.total_cpu == 250
        assert pod.total_memory == 512

    def test_multi_container_totals(self):
        spec = PodSpec(
            name="multi", namespace="default",
            containers=[
                ContainerSpec("a", "img1", resources=ResourceRequirements(200, 256)),
                ContainerSpec("b", "img2", resources=ResourceRequirements(300, 512)),
            ],
        )
        pod = Pod(pod_id="p1", spec=spec)
        assert pod.total_cpu == 500
        assert pod.total_memory == 768
