"""
Control plane — the brain of the orchestrator.

Runs three background loops:
  1. Reconciler     — ensures actual state matches desired state
  2. Health monitor — detects dead nodes via missed heartbeats
  3. Deployment controller — maintains replica count for deployments

Also exposes internal endpoints for node agents to call.
"""

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Optional

import httpx
import structlog

from src.models.models import (
    Node, Pod, Deployment, PodPhase, NodeStatus,
    NodeResources, PodSpec, ContainerSpec, ResourceRequirements, RestartPolicy
)
from src.controlplane.store import ClusterStore
from src.scheduler.scheduler import Scheduler, SchedulingStrategy

logger = structlog.get_logger(__name__)

NODE_TIMEOUT_SECONDS = 30   # mark node NotReady if no heartbeat for this long
RECONCILE_INTERVAL   = 15   # seconds between reconcile loops


class ControlPlane:
    def __init__(self, store: ClusterStore, scheduler: Scheduler):
        self.store = store
        self.scheduler = scheduler

    # ─── Pod lifecycle ────────────────────────────────────────────────────────

    async def submit_pod(self, spec: PodSpec) -> Pod:
        """Create a pod and attempt to schedule it immediately."""
        pod = self.store.create_pod(spec)
        await self._schedule_pod(pod)
        return pod

    async def _schedule_pod(self, pod: Pod) -> bool:
        """Attempt to schedule a pending pod onto a node."""
        node = self.scheduler.schedule(pod)
        if not node:
            logger.warning("Pod unschedulable", pod_id=pod.pod_id)
            self.store.update_pod_phase(pod.pod_id, PodPhase.PENDING, "no schedulable nodes")
            return False

        # Tell node agent to start the pod
        success = await self._dispatch_pod_to_node(pod, node)
        if not success:
            self.store.update_pod_phase(pod.pod_id, PodPhase.FAILED, "agent dispatch failed")
            return False

        return True

    async def _dispatch_pod_to_node(self, pod: Pod, node: Node) -> bool:
        """Send the pod spec to the node agent via HTTP."""
        containers = []
        for c in pod.spec.containers:
            containers.append({
                "name": c.name,
                "image": c.image,
                "command": c.command,
                "env": c.env,
                "ports": c.ports,
                "cpu_millicores": c.resources.cpu_millicores,
                "memory_mb": c.resources.memory_mb,
            })

        payload = {
            "pod_id": pod.pod_id,
            "containers": containers,
            "restart_policy": pod.spec.restart_policy.value,
        }

        try:
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    f"{node.agent_url}/pods/run",
                    json=payload,
                    timeout=30,
                )
                resp.raise_for_status()
                logger.info("Pod dispatched to node", pod_id=pod.pod_id, node_id=node.node_id)
                return True
        except Exception as e:
            logger.error("Dispatch failed", pod_id=pod.pod_id, node_id=node.node_id, error=str(e))
            return False

    async def delete_pod(self, pod_id: str) -> bool:
        """Stop and remove a pod from its node."""
        pod = self.store.get_pod(pod_id)
        if not pod:
            return False

        if pod.node_id:
            node = self.store.get_node(pod.node_id)
            if node:
                try:
                    async with httpx.AsyncClient() as client:
                        await client.post(
                            f"{node.agent_url}/pods/stop",
                            json={"pod_id": pod_id},
                            timeout=15,
                        )
                except Exception as e:
                    logger.warning("Stop command failed", pod_id=pod_id, error=str(e))

        self.store.delete_pod(pod_id)
        return True

    # ─── Node management ──────────────────────────────────────────────────────

    def register_node(self, node_id: str, hostname: str, address: str, port: int) -> Node:
        node = Node(
            node_id=node_id,
            hostname=hostname,
            address=address,
            port=port,
            status=NodeStatus.READY,
            last_heartbeat=datetime.utcnow(),
        )
        return self.store.register_node(node)

    def handle_heartbeat(self, node_id: str, resources: NodeResources) -> Optional[Node]:
        return self.store.update_node_heartbeat(node_id, resources)

    def handle_phase_update(self, pod_id: str, phase: PodPhase, message: str):
        self.store.update_pod_phase(pod_id, phase, message)
        logger.info("Phase updated", pod_id=pod_id, phase=phase)

    # ─── Deployment controller ────────────────────────────────────────────────

    async def create_deployment(self, deployment: Deployment) -> Deployment:
        dep = self.store.create_deployment(deployment)
        await self._reconcile_deployment(dep)
        return dep

    async def _reconcile_deployment(self, dep: Deployment):
        """Ensure the deployment has exactly `replicas` running pods."""
        current_pod_ids = [
            pid for pid in dep.pod_ids
            if self.store.get_pod(pid) and self.store.get_pod(pid).phase != PodPhase.FAILED
        ]
        current = len(current_pod_ids)
        desired = dep.replicas

        if current < desired:
            # Scale up
            for i in range(desired - current):
                spec = PodSpec(
                    name=f"{dep.name}-{uuid.uuid4().hex[:5]}",
                    namespace=dep.namespace,
                    containers=dep.pod_spec.containers,
                    restart_policy=dep.pod_spec.restart_policy,
                    labels={**dep.labels, "deployment": dep.deployment_id},
                )
                pod = await self.submit_pod(spec)
                current_pod_ids.append(pod.pod_id)
                logger.info("Deployment scaled up", deployment=dep.name, pod_id=pod.pod_id)

        elif current > desired:
            # Scale down — remove excess pods
            excess = current_pod_ids[desired:]
            for pid in excess:
                await self.delete_pod(pid)
                current_pod_ids.remove(pid)
                logger.info("Deployment scaled down", deployment=dep.name, pod_id=pid)

        self.store.update_deployment_pods(dep.deployment_id, current_pod_ids)

    # ─── Background loops ─────────────────────────────────────────────────────

    async def health_monitor_loop(self):
        """Detect nodes that have stopped sending heartbeats."""
        while True:
            await asyncio.sleep(10)
            cutoff = datetime.utcnow() - timedelta(seconds=NODE_TIMEOUT_SECONDS)
            for node in self.store.list_nodes():
                if node.last_heartbeat and node.last_heartbeat < cutoff:
                    if node.status == NodeStatus.READY:
                        self.store.mark_node_not_ready(node.node_id)
                        logger.warning("Node timed out", node_id=node.node_id)
                        # Reschedule pods from dead node
                        await self._evacuate_node(node.node_id)

    async def _evacuate_node(self, node_id: str):
        """Move all pods from a dead node back to pending for rescheduling."""
        pods = self.store.pods_on_node(node_id)
        for pod in pods:
            if pod.phase == PodPhase.RUNNING:
                self.store.update_pod_phase(pod.pod_id, PodPhase.PENDING, f"node {node_id} failed")
                pod.node_id = None
                logger.info("Pod evacuated", pod_id=pod.pod_id, from_node=node_id)

    async def reconcile_loop(self):
        """
        Main reconcile loop — continuously drives actual state toward desired state.
        Handles: pending pods, failed pods with restart policy, deployment drift.
        """
        while True:
            await asyncio.sleep(RECONCILE_INTERVAL)
            # Reschedule pending pods
            for pod in self.store.list_pods():
                if pod.phase == PodPhase.PENDING:
                    logger.info("Reconciling pending pod", pod_id=pod.pod_id)
                    await self._schedule_pod(pod)

                # Restart failed pods if RestartPolicy says so
                elif pod.phase == PodPhase.FAILED:
                    if pod.spec.restart_policy == RestartPolicy.ALWAYS:
                        pod.restart_count += 1
                        self.store.update_pod_phase(pod.pod_id, PodPhase.PENDING, "restarting after failure")
                        logger.info("Restarting failed pod", pod_id=pod.pod_id, restart_count=pod.restart_count)

            # Reconcile deployments
            for dep in self.store.list_deployments():
                await self._reconcile_deployment(dep)

            # Sync service endpoints
            for svc in self.store.list_services():
                self.store.sync_service_endpoints(svc.service_id)
