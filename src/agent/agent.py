"""
Node agent (kubelet equivalent).

Runs on every worker node. Responsibilities:
  1. Register with the control plane on startup
  2. Send heartbeats with real resource usage every N seconds
  3. Receive pod assignments from the control plane and start containers via Docker SDK
  4. Monitor running containers — detect crashes and report back
  5. Stop/remove containers when pods are deleted
  6. Expose a local HTTP API for the control plane to send commands
"""

import asyncio
import os
import platform
import time
import uuid
from datetime import datetime
from typing import Optional

import docker
import httpx
import psutil
import structlog
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from src.models.models import (
    ContainerSpec, NodeResources, PodPhase
)

logger = structlog.get_logger(__name__)

CONTROL_PLANE_URL = os.environ.get("CONTROL_PLANE_URL", "http://localhost:8000")
AGENT_PORT        = int(os.environ.get("AGENT_PORT", "8001"))
HEARTBEAT_INTERVAL = int(os.environ.get("HEARTBEAT_INTERVAL", "10"))

# ─── Docker client ────────────────────────────────────────────────────────────

docker_client = docker.from_env()

# ─── Agent state ──────────────────────────────────────────────────────────────

NODE_ID   = os.environ.get("NODE_ID", f"node-{uuid.uuid4().hex[:6]}")
HOSTNAME  = platform.node()
AGENT_IP  = os.environ.get("AGENT_IP", "127.0.0.1")

running_containers: dict[str, dict] = {}  # pod_id -> {container_name -> container_id}

# ─── FastAPI app ──────────────────────────────────────────────────────────────

app = FastAPI(title=f"Node Agent — {NODE_ID}")


class RunPodRequest(BaseModel):
    pod_id: str
    containers: list[dict]
    restart_policy: str = "Always"


class StopPodRequest(BaseModel):
    pod_id: str


@app.get("/health")
def health():
    return {"node_id": NODE_ID, "status": "ok"}


@app.get("/resources")
def get_resources():
    return _collect_resources().__dict__


@app.post("/pods/run")
async def run_pod(req: RunPodRequest):
    """Called by control plane to start a pod on this node."""
    try:
        container_ids = {}
        for cspec in req.containers:
            cid = await _start_container(req.pod_id, cspec)
            container_ids[cspec["name"]] = cid

        running_containers[req.pod_id] = container_ids
        logger.info("Pod started", pod_id=req.pod_id, containers=container_ids)

        # Report running back to control plane
        await _report_phase(req.pod_id, PodPhase.RUNNING)
        return {"pod_id": req.pod_id, "container_ids": container_ids}

    except Exception as e:
        logger.error("Failed to start pod", pod_id=req.pod_id, error=str(e))
        await _report_phase(req.pod_id, PodPhase.FAILED, message=str(e))
        raise HTTPException(500, str(e))


@app.post("/pods/stop")
async def stop_pod(req: StopPodRequest):
    """Called by control plane to terminate a pod."""
    containers = running_containers.pop(req.pod_id, {})
    for name, cid in containers.items():
        try:
            container = docker_client.containers.get(cid)
            container.stop(timeout=10)
            container.remove(force=True)
            logger.info("Container stopped", pod_id=req.pod_id, container=name)
        except docker.errors.NotFound:
            pass
        except Exception as e:
            logger.warning("Error stopping container", container=name, error=str(e))
    return {"pod_id": req.pod_id, "stopped": True}


@app.get("/pods")
def list_pods():
    """Return running pod state on this node."""
    return {"node_id": NODE_ID, "pods": list(running_containers.keys())}


# ─── Container management ─────────────────────────────────────────────────────

async def _start_container(pod_id: str, cspec: dict) -> str:
    """Pull image if needed and start a Docker container."""
    image = cspec["image"]
    name  = cspec["name"]
    env   = cspec.get("env", {})
    ports = cspec.get("ports", [])
    cmd   = cspec.get("command", None)

    logger.info("Pulling image", image=image)
    try:
        docker_client.images.pull(image)
    except Exception as e:
        logger.warning("Pull failed (may already exist)", image=image, error=str(e))

    port_bindings = {f"{p}/tcp": None for p in ports}

    container = docker_client.containers.run(
        image=image,
        name=f"{pod_id}-{name}",
        command=cmd or None,
        environment=env,
        ports=port_bindings,
        detach=True,
        labels={"pod_id": pod_id, "managed_by": "nemo-orchestrator"},
        mem_limit=f"{cspec.get('memory_mb', 128)}m",
        nano_cpus=int(cspec.get("cpu_millicores", 100) * 1_000_000),
        restart_policy={"Name": "on-failure", "MaximumRetryCount": 3},
    )
    return container.id


# ─── Resource collection ──────────────────────────────────────────────────────

def _collect_resources() -> NodeResources:
    cpu_percent = psutil.cpu_percent(interval=0.1)
    mem = psutil.virtual_memory()
    cpu_total = int(psutil.cpu_count() * 1000)
    cpu_used  = int(cpu_total * cpu_percent / 100)
    mem_total = int(mem.total / 1024 / 1024)
    mem_used  = int(mem.used  / 1024 / 1024)
    return NodeResources(
        cpu_millicores_total=cpu_total,
        cpu_millicores_used=cpu_used,
        memory_mb_total=mem_total,
        memory_mb_used=mem_used,
    )


# ─── Control plane communication ──────────────────────────────────────────────

async def _report_phase(pod_id: str, phase: PodPhase, message: str = ""):
    async with httpx.AsyncClient() as client:
        try:
            await client.post(
                f"{CONTROL_PLANE_URL}/internal/pods/{pod_id}/phase",
                json={"phase": phase.value, "message": message},
                timeout=5,
            )
        except Exception as e:
            logger.warning("Failed to report phase", pod_id=pod_id, error=str(e))


async def _heartbeat_loop():
    """Send heartbeat with resource metrics to control plane every N seconds."""
    async with httpx.AsyncClient() as client:
        # Register on startup
        try:
            await client.post(
                f"{CONTROL_PLANE_URL}/internal/nodes/register",
                json={
                    "node_id": NODE_ID,
                    "hostname": HOSTNAME,
                    "address": AGENT_IP,
                    "port": AGENT_PORT,
                },
                timeout=10,
            )
            logger.info("Registered with control plane", node_id=NODE_ID)
        except Exception as e:
            logger.error("Registration failed", error=str(e))

        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            resources = _collect_resources()
            try:
                await client.post(
                    f"{CONTROL_PLANE_URL}/internal/nodes/{NODE_ID}/heartbeat",
                    json=resources.__dict__,
                    timeout=5,
                )
            except Exception as e:
                logger.warning("Heartbeat failed", error=str(e))


async def _watch_containers():
    """
    Periodically check all managed containers.
    If a container has exited unexpectedly, report FAILED to control plane.
    """
    while True:
        await asyncio.sleep(15)
        for pod_id, containers in list(running_containers.items()):
            for name, cid in containers.items():
                try:
                    container = docker_client.containers.get(cid)
                    if container.status == "exited":
                        exit_code = container.attrs["State"]["ExitCode"]
                        logger.warning("Container exited", pod_id=pod_id, container=name, exit_code=exit_code)
                        await _report_phase(pod_id, PodPhase.FAILED, f"container {name} exited with code {exit_code}")
                except docker.errors.NotFound:
                    logger.warning("Container not found", pod_id=pod_id, container=name)
                    await _report_phase(pod_id, PodPhase.FAILED, f"container {name} not found")


@app.on_event("startup")
async def startup():
    asyncio.create_task(_heartbeat_loop())
    asyncio.create_task(_watch_containers())
    logger.info("Node agent started", node_id=NODE_ID, port=AGENT_PORT)


if __name__ == "__main__":
    uvicorn.run("src.agent.agent:app", host="0.0.0.0", port=AGENT_PORT, reload=False)
