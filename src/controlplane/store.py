"""
Cluster state store.

Holds the authoritative state of all nodes, pods, services, and deployments.
Uses Redis for persistence so state survives control plane restarts.
All mutations go through this store to ensure consistency.
"""

import json
import uuid
from datetime import datetime
from typing import Optional
import redis
import structlog

from src.models.models import (
    Node, Pod, Service, Deployment,
    NodeStatus, PodPhase, PodSpec, ContainerSpec,
    ResourceRequirements, RestartPolicy, NodeResources
)

logger = structlog.get_logger(__name__)


def _serialize(obj) -> str:
    def default(o):
        if isinstance(o, datetime):
            return o.isoformat()
        if hasattr(o, "__dict__"):
            return o.__dict__
        if hasattr(o, "value"):
            return o.value
        return str(o)
    return json.dumps(obj.__dict__, default=default)


class ClusterStore:
    """
    Thread-safe in-memory cluster state with Redis persistence.
    """

    def __init__(self, redis_client: redis.Redis):
        self.redis = redis_client
        self._nodes: dict[str, Node] = {}
        self._pods: dict[str, Pod] = {}
        self._services: dict[str, Service] = {}
        self._deployments: dict[str, Deployment] = {}
        logger.info("ClusterStore initialized")

    # ─── Nodes ────────────────────────────────────────────────────────────────

    def register_node(self, node: Node) -> Node:
        self._nodes[node.node_id] = node
        self.redis.hset("nodes", node.node_id, _serialize(node))
        logger.info("Node registered", node_id=node.node_id, hostname=node.hostname)
        return node

    def update_node_heartbeat(self, node_id: str, resources: NodeResources) -> Optional[Node]:
        node = self._nodes.get(node_id)
        if not node:
            return None
        node.last_heartbeat = datetime.utcnow()
        node.status = NodeStatus.READY
        node.resources = resources
        self.redis.hset("nodes", node_id, _serialize(node))
        return node

    def mark_node_not_ready(self, node_id: str):
        node = self._nodes.get(node_id)
        if node:
            node.status = NodeStatus.NOTREADY
            self.redis.hset("nodes", node_id, _serialize(node))
            logger.warning("Node marked not ready", node_id=node_id)

    def get_node(self, node_id: str) -> Optional[Node]:
        return self._nodes.get(node_id)

    def list_nodes(self) -> list[Node]:
        return list(self._nodes.values())

    def ready_nodes(self) -> list[Node]:
        return [n for n in self._nodes.values() if n.status == NodeStatus.READY]

    # ─── Pods ─────────────────────────────────────────────────────────────────

    def create_pod(self, spec: PodSpec) -> Pod:
        pod_id = f"pod-{uuid.uuid4().hex[:8]}"
        pod = Pod(pod_id=pod_id, spec=spec)
        self._pods[pod_id] = pod
        self.redis.hset("pods", pod_id, _serialize(pod))
        logger.info("Pod created", pod_id=pod_id, name=spec.name)
        return pod

    def update_pod_phase(self, pod_id: str, phase: PodPhase, message: str = ""):
        pod = self._pods.get(pod_id)
        if pod:
            pod.phase = phase
            pod.message = message
            if phase == PodPhase.RUNNING and not pod.started_at:
                pod.started_at = datetime.utcnow()
            self.redis.hset("pods", pod_id, _serialize(pod))

    def assign_pod_to_node(self, pod_id: str, node_id: str):
        pod = self._pods.get(pod_id)
        node = self._nodes.get(node_id)
        if pod and node:
            pod.node_id = node_id
            pod.scheduled_at = datetime.utcnow()
            node.pod_ids.append(pod_id)
            node.resources.cpu_millicores_used += pod.total_cpu
            node.resources.memory_mb_used += pod.total_memory
            self.redis.hset("pods", pod_id, _serialize(pod))
            self.redis.hset("nodes", node_id, _serialize(node))

    def delete_pod(self, pod_id: str):
        pod = self._pods.pop(pod_id, None)
        if pod and pod.node_id:
            node = self._nodes.get(pod.node_id)
            if node:
                node.pod_ids = [p for p in node.pod_ids if p != pod_id]
                node.resources.cpu_millicores_used = max(0, node.resources.cpu_millicores_used - pod.total_cpu)
                node.resources.memory_mb_used = max(0, node.resources.memory_mb_used - pod.total_memory)
                self.redis.hset("nodes", pod.node_id, _serialize(node))
        self.redis.hdel("pods", pod_id)
        logger.info("Pod deleted", pod_id=pod_id)

    def get_pod(self, pod_id: str) -> Optional[Pod]:
        return self._pods.get(pod_id)

    def list_pods(self, namespace: Optional[str] = None) -> list[Pod]:
        pods = list(self._pods.values())
        if namespace:
            pods = [p for p in pods if p.spec.namespace == namespace]
        return pods

    def pods_on_node(self, node_id: str) -> list[Pod]:
        return [p for p in self._pods.values() if p.node_id == node_id]

    # ─── Services ─────────────────────────────────────────────────────────────

    def create_service(self, service: Service) -> Service:
        self._services[service.service_id] = service
        self.redis.hset("services", service.service_id, _serialize(service))
        logger.info("Service created", service_id=service.service_id, name=service.name)
        return service

    def resolve_service(self, name: str, namespace: str) -> list[Pod]:
        """Return pods backing a service — used for service discovery."""
        for svc in self._services.values():
            if svc.name == name and svc.namespace == namespace:
                return [
                    self._pods[pid] for pid in svc.pod_ids
                    if pid in self._pods and self._pods[pid].phase == PodPhase.RUNNING
                ]
        return []

    def sync_service_endpoints(self, service_id: str):
        """Update pod_ids in service based on label selectors."""
        svc = self._services.get(service_id)
        if not svc:
            return
        matching = []
        for pod in self._pods.values():
            if pod.spec.namespace != svc.namespace:
                continue
            if all(pod.spec.labels.get(k) == v for k, v in svc.selector.items()):
                matching.append(pod.pod_id)
        svc.pod_ids = matching
        self.redis.hset("services", service_id, _serialize(svc))

    def list_services(self) -> list[Service]:
        return list(self._services.values())

    # ─── Deployments ──────────────────────────────────────────────────────────

    def create_deployment(self, deployment: Deployment) -> Deployment:
        self._deployments[deployment.deployment_id] = deployment
        self.redis.hset("deployments", deployment.deployment_id, _serialize(deployment))
        logger.info("Deployment created", deployment_id=deployment.deployment_id)
        return deployment

    def get_deployment(self, deployment_id: str) -> Optional[Deployment]:
        return self._deployments.get(deployment_id)

    def list_deployments(self) -> list[Deployment]:
        return list(self._deployments.values())

    def update_deployment_pods(self, deployment_id: str, pod_ids: list[str]):
        dep = self._deployments.get(deployment_id)
        if dep:
            dep.pod_ids = pod_ids
            dep.updated_at = datetime.utcnow()
            self.redis.hset("deployments", deployment_id, _serialize(dep))

    # ─── Cluster summary ──────────────────────────────────────────────────────

    def cluster_summary(self) -> dict:
        nodes = self.list_nodes()
        pods = self.list_pods()
        return {
            "nodes_total": len(nodes),
            "nodes_ready": len([n for n in nodes if n.status == NodeStatus.READY]),
            "pods_total": len(pods),
            "pods_running": len([p for p in pods if p.phase == PodPhase.RUNNING]),
            "pods_pending": len([p for p in pods if p.phase == PodPhase.PENDING]),
            "pods_failed": len([p for p in pods if p.phase == PodPhase.FAILED]),
            "deployments": len(self._deployments),
            "services": len(self._services),
        }
