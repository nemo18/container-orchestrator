"""
Pod scheduler.

Implements three scheduling strategies:
  1. LeastRequested  — schedule on the node with most available resources (default)
  2. BinPacking      — pack pods tightly to free up entire nodes
  3. Random          — random node selection (useful for testing)

Also supports:
  - Node affinity (node_selector field on PodSpec)
  - Resource filtering (skip nodes that can't fit the pod)
"""

import random
from enum import Enum
from typing import Optional
import structlog

from src.models.models import Pod, Node, NodeStatus
from src.controlplane.store import ClusterStore

logger = structlog.get_logger(__name__)


class SchedulingStrategy(str, Enum):
    LEAST_REQUESTED = "least_requested"
    BIN_PACKING     = "bin_packing"
    RANDOM          = "random"


class Scheduler:
    def __init__(self, store: ClusterStore, strategy: SchedulingStrategy = SchedulingStrategy.LEAST_REQUESTED):
        self.store = store
        self.strategy = strategy
        logger.info("Scheduler initialized", strategy=strategy)

    def schedule(self, pod: Pod) -> Optional[Node]:
        """
        Select a node for the given pod.
        Returns the chosen Node, or None if no suitable node exists.
        """
        candidates = self._filter_nodes(pod)
        if not candidates:
            logger.warning("No schedulable nodes", pod_id=pod.pod_id, required_cpu=pod.total_cpu, required_mem=pod.total_memory)
            return None

        node = self._select(pod, candidates)
        if node:
            self.store.assign_pod_to_node(pod.pod_id, node.node_id)
            logger.info(
                "Pod scheduled",
                pod_id=pod.pod_id,
                node_id=node.node_id,
                strategy=self.strategy,
            )
        return node

    def _filter_nodes(self, pod: Pod) -> list[Node]:
        """Remove nodes that cannot run this pod."""
        nodes = self.store.ready_nodes()
        candidates = []
        for node in nodes:
            # Resource check
            if not node.can_schedule(pod):
                continue
            # Node selector / affinity
            if pod.spec.node_selector and node.node_id != pod.spec.node_selector:
                continue
            candidates.append(node)
        return candidates

    def _select(self, pod: Pod, candidates: list[Node]) -> Optional[Node]:
        if self.strategy == SchedulingStrategy.LEAST_REQUESTED:
            return self._least_requested(candidates)
        elif self.strategy == SchedulingStrategy.BIN_PACKING:
            return self._bin_packing(candidates)
        else:
            return random.choice(candidates)

    def _least_requested(self, nodes: list[Node]) -> Node:
        """
        Score = (cpu_available / cpu_total + mem_available / mem_total) / 2
        Pick highest score — spreads load evenly across nodes.
        """
        def score(n: Node) -> float:
            cpu_score = n.resources.cpu_available / n.resources.cpu_millicores_total
            mem_score = n.resources.memory_available / n.resources.memory_mb_total
            return (cpu_score + mem_score) / 2

        return max(nodes, key=score)

    def _bin_packing(self, nodes: list[Node]) -> Node:
        """
        Score = (cpu_used / cpu_total + mem_used / mem_total) / 2
        Pick highest score — packs pods tightly, freeing up other nodes.
        """
        def score(n: Node) -> float:
            cpu_score = n.resources.cpu_millicores_used / n.resources.cpu_millicores_total
            mem_score = n.resources.memory_mb_used / n.resources.memory_mb_total
            return (cpu_score + mem_score) / 2

        return max(nodes, key=score)

    def preempt(self, pod: Pod) -> Optional[Node]:
        """
        If no node can fit the pod, attempt preemption:
        evict a lower-priority pod from a node to make room.
        (Simplified: evict the most recently started pod.)
        """
        for node in self.store.list_nodes():
            if node.status != NodeStatus.READY:
                continue
            pods_on_node = self.store.pods_on_node(node.node_id)
            # Sort by started_at descending — evict newest first
            pods_on_node.sort(key=lambda p: p.started_at or p.created_at, reverse=True)
            for candidate in pods_on_node:
                freed_cpu = node.resources.cpu_available + candidate.total_cpu
                freed_mem = node.resources.memory_available + candidate.total_memory
                if freed_cpu >= pod.total_cpu and freed_mem >= pod.total_memory:
                    logger.warning(
                        "Preempting pod",
                        evicted_pod=candidate.pod_id,
                        for_pod=pod.pod_id,
                        node_id=node.node_id,
                    )
                    return node
        return None
