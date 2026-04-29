"""
FastAPI application.

Public API  — used by CLI / dashboard
Internal API — used by node agents
"""

import asyncio
import os
import uuid
from datetime import datetime
from typing import Optional

import redis
import structlog
import uvicorn
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from src.models.models import (
    PodSpec, ContainerSpec, ResourceRequirements, RestartPolicy,
    PodPhase, NodeResources, Deployment, Service
)
from src.controlplane.store import ClusterStore
from src.controlplane.controlplane import ControlPlane
from src.scheduler.scheduler import Scheduler, SchedulingStrategy

logger = structlog.get_logger(__name__)

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

redis_client = redis.from_url(REDIS_URL)
store        = ClusterStore(redis_client)
scheduler    = Scheduler(store, SchedulingStrategy.LEAST_REQUESTED)
cp           = ControlPlane(store, scheduler)

app = FastAPI(title="NemoOrchestrator API", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ─── Pydantic schemas ─────────────────────────────────────────────────────────

class ContainerSpecSchema(BaseModel):
    name: str
    image: str
    command: list[str] = []
    env: dict[str, str] = {}
    ports: list[int] = []
    cpu_millicores: int = 100
    memory_mb: int = 128


class PodSubmitRequest(BaseModel):
    name: str
    namespace: str = "default"
    containers: list[ContainerSpecSchema]
    restart_policy: str = "Always"
    labels: dict[str, str] = {}
    node_selector: Optional[str] = None


class DeploymentRequest(BaseModel):
    name: str
    namespace: str = "default"
    replicas: int = 1
    containers: list[ContainerSpecSchema]
    labels: dict[str, str] = {}


class ServiceRequest(BaseModel):
    name: str
    namespace: str = "default"
    selector: dict[str, str]
    port: int
    target_port: int


class PhaseUpdateRequest(BaseModel):
    phase: str
    message: str = ""


class HeartbeatRequest(BaseModel):
    cpu_millicores_total: int
    cpu_millicores_used: int
    memory_mb_total: int
    memory_mb_used: int


class NodeRegisterRequest(BaseModel):
    node_id: str
    hostname: str
    address: str
    port: int = 8001


# ─── Public API ───────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}


@app.get("/cluster")
def cluster_summary():
    return store.cluster_summary()


# Nodes
@app.get("/nodes")
def list_nodes():
    return [
        {
            "node_id": n.node_id,
            "hostname": n.hostname,
            "address": n.address,
            "status": n.status,
            "cpu_used": n.resources.cpu_millicores_used,
            "cpu_total": n.resources.cpu_millicores_total,
            "cpu_percent": n.resources.cpu_percent,
            "memory_used": n.resources.memory_mb_used,
            "memory_total": n.resources.memory_mb_total,
            "memory_percent": n.resources.memory_percent,
            "pod_count": len(n.pod_ids),
            "last_heartbeat": n.last_heartbeat.isoformat() if n.last_heartbeat else None,
        }
        for n in store.list_nodes()
    ]


# Pods
@app.get("/pods")
def list_pods(namespace: Optional[str] = None):
    return [
        {
            "pod_id": p.pod_id,
            "name": p.spec.name,
            "namespace": p.spec.namespace,
            "phase": p.phase,
            "node_id": p.node_id,
            "restart_count": p.restart_count,
            "message": p.message,
            "created_at": p.created_at.isoformat(),
            "started_at": p.started_at.isoformat() if p.started_at else None,
            "containers": [c.name for c in p.spec.containers],
            "labels": p.spec.labels,
        }
        for p in store.list_pods(namespace)
    ]


@app.post("/pods", status_code=201)
async def submit_pod(req: PodSubmitRequest):
    containers = [
        ContainerSpec(
            name=c.name,
            image=c.image,
            command=c.command,
            env=c.env,
            ports=c.ports,
            resources=ResourceRequirements(
                cpu_millicores=c.cpu_millicores,
                memory_mb=c.memory_mb,
            ),
        )
        for c in req.containers
    ]
    spec = PodSpec(
        name=req.name,
        namespace=req.namespace,
        containers=containers,
        restart_policy=RestartPolicy(req.restart_policy),
        labels=req.labels,
        node_selector=req.node_selector,
    )
    pod = await cp.submit_pod(spec)
    return {"pod_id": pod.pod_id, "phase": pod.phase, "name": pod.spec.name}


@app.get("/pods/{pod_id}")
def get_pod(pod_id: str):
    pod = store.get_pod(pod_id)
    if not pod:
        raise HTTPException(404, f"Pod {pod_id} not found")
    return {
        "pod_id": pod.pod_id,
        "name": pod.spec.name,
        "namespace": pod.spec.namespace,
        "phase": pod.phase,
        "node_id": pod.node_id,
        "restart_count": pod.restart_count,
        "message": pod.message,
        "created_at": pod.created_at.isoformat(),
        "started_at": pod.started_at.isoformat() if pod.started_at else None,
    }


@app.delete("/pods/{pod_id}")
async def delete_pod(pod_id: str):
    ok = await cp.delete_pod(pod_id)
    if not ok:
        raise HTTPException(404, f"Pod {pod_id} not found")
    return {"deleted": pod_id}


# Deployments
@app.get("/deployments")
def list_deployments():
    return [
        {
            "deployment_id": d.deployment_id,
            "name": d.name,
            "namespace": d.namespace,
            "replicas": d.replicas,
            "ready_replicas": d.ready_replicas,
            "created_at": d.created_at.isoformat(),
        }
        for d in store.list_deployments()
    ]


@app.post("/deployments", status_code=201)
async def create_deployment(req: DeploymentRequest):
    containers = [
        ContainerSpec(
            name=c.name, image=c.image, command=c.command,
            env=c.env, ports=c.ports,
            resources=ResourceRequirements(cpu_millicores=c.cpu_millicores, memory_mb=c.memory_mb),
        )
        for c in req.containers
    ]
    pod_spec = PodSpec(
        name=req.name,
        namespace=req.namespace,
        containers=containers,
        labels=req.labels,
    )
    dep = Deployment(
        deployment_id=f"dep-{uuid.uuid4().hex[:8]}",
        name=req.name,
        namespace=req.namespace,
        replicas=req.replicas,
        pod_spec=pod_spec,
        labels=req.labels,
    )
    dep = await cp.create_deployment(dep)
    return {"deployment_id": dep.deployment_id, "name": dep.name, "replicas": dep.replicas}


# Services
@app.get("/services")
def list_services():
    return [
        {
            "service_id": s.service_id,
            "name": s.name,
            "namespace": s.namespace,
            "selector": s.selector,
            "port": s.port,
            "endpoint_count": len(s.pod_ids),
        }
        for s in store.list_services()
    ]


@app.post("/services", status_code=201)
def create_service(req: ServiceRequest):
    svc = Service(
        service_id=f"svc-{uuid.uuid4().hex[:8]}",
        name=req.name,
        namespace=req.namespace,
        selector=req.selector,
        port=req.port,
        target_port=req.target_port,
    )
    store.create_service(svc)
    store.sync_service_endpoints(svc.service_id)
    return {"service_id": svc.service_id, "name": svc.name}


# ─── Internal API (node agents only) ─────────────────────────────────────────

@app.post("/internal/nodes/register")
def register_node(req: NodeRegisterRequest):
    node = cp.register_node(req.node_id, req.hostname, req.address, req.port)
    return {"node_id": node.node_id, "status": node.status}


@app.post("/internal/nodes/{node_id}/heartbeat")
def heartbeat(node_id: str, req: HeartbeatRequest):
    resources = NodeResources(
        cpu_millicores_total=req.cpu_millicores_total,
        cpu_millicores_used=req.cpu_millicores_used,
        memory_mb_total=req.memory_mb_total,
        memory_mb_used=req.memory_mb_used,
    )
    node = cp.handle_heartbeat(node_id, resources)
    if not node:
        raise HTTPException(404, f"Node {node_id} not found")
    return {"ok": True}


@app.post("/internal/pods/{pod_id}/phase")
def update_phase(pod_id: str, req: PhaseUpdateRequest):
    cp.handle_phase_update(pod_id, PodPhase(req.phase), req.message)
    return {"ok": True}


# ─── Startup ──────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    asyncio.create_task(cp.reconcile_loop())
    asyncio.create_task(cp.health_monitor_loop())
    logger.info("Control plane started")


if __name__ == "__main__":
    uvicorn.run("src.api.app:app", host="0.0.0.0", port=8000, reload=True)
