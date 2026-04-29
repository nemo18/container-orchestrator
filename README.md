# Container Orchestrator

A mini Kubernetes built from scratch in Python. Schedules Docker containers across multiple worker nodes, handles node failures, restarts crashed pods, and maintains deployment replica counts — all driven by a reconciliation loop.

---

## Architecture

```
                    ┌─────────────────────────────────┐
                    │         Control Plane            │
                    │                                  │
   Dashboard/CLI ──►│  FastAPI  ──►  ClusterStore      │
                    │               (Redis-backed)      │
                    │                    │              │
                    │  Scheduler ◄───────┤              │
                    │  (LeastReq/BinPack)│              │
                    │                    │              │
                    │  Reconcile Loop ◄──┤              │
                    │  Health Monitor    │              │
                    └──────────┬─────────┘
                               │ HTTP
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
        ┌──────────┐    ┌──────────┐    ┌──────────┐
        │  Node 1  │    │  Node 2  │    │  Node N  │
        │  Agent   │    │  Agent   │    │  Agent   │
        │          │    │          │    │          │
        │ Docker   │    │ Docker   │    │ Docker   │
        │ Engine   │    │ Engine   │    │ Engine   │
        └──────────┘    └──────────┘    └──────────┘
```

**Flow:**
1. User submits a Pod or Deployment via REST API
2. Scheduler scores all ready nodes and picks the best one
3. Control plane dispatches the pod to the chosen node agent via HTTP
4. Node agent starts Docker containers using the Docker SDK
5. Node agent sends heartbeats every 10s with real CPU/memory metrics
6. Reconcile loop runs every 15s — reschedules pending pods, restarts failed ones
7. Health monitor detects dead nodes and evacuates their pods

---

## Features

- **Scheduler** — LeastRequested (spread) and BinPacking strategies with resource filtering
- **Node affinity** — pin pods to specific nodes with `node_selector`
- **Deployments** — desired replica count maintained automatically
- **Services** — label-selector-based service discovery
- **Health monitoring** — heartbeat timeout detection with automatic pod evacuation
- **Restart policies** — Always / OnFailure / Never
- **Reconcile loop** — continuously drives actual state toward desired state
- **Redis persistence** — cluster state survives control plane restarts
- **React dashboard** — live cluster view, node resources, pod table, deploy form

---

## Tech Stack

| Component | Technology |
|---|---|
| Control Plane | Python, FastAPI, asyncio |
| Node Agent | Python, Docker SDK, psutil |
| Scheduler | Custom BinPacking / LeastRequested |
| State Store | Redis |
| Container Runtime | Docker |
| Dashboard | React 18, Vite |
| Local Dev | Docker Compose |

---

## Getting Started

```bash
git clone https://github.com/nemo18/container-orchestrator
cd container-orchestrator
docker-compose up -d
```

- Control plane API: http://localhost:8000
- API docs: http://localhost:8000/docs
- Dashboard: http://localhost:3000
- Node agent 1: http://localhost:8001
- Node agent 2: http://localhost:8002

### Run tests

```bash
pip install -r requirements.txt
pytest tests/ -v
```

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/cluster` | Cluster summary |
| `GET` | `/nodes` | All nodes + resource usage |
| `GET` | `/pods` | All pods |
| `POST` | `/pods` | Submit a pod |
| `DELETE` | `/pods/{id}` | Delete a pod |
| `GET` | `/deployments` | All deployments |
| `POST` | `/deployments` | Create a deployment |
| `GET` | `/services` | All services |
| `POST` | `/services` | Create a service |

### Submit a pod

```bash
curl -X POST http://localhost:8000/pods \
  -H "Content-Type: application/json" \
  -d '{
    "name": "web",
    "namespace": "default",
    "containers": [{
      "name": "nginx",
      "image": "nginx:latest",
      "ports": [80],
      "cpu_millicores": 100,
      "memory_mb": 128
    }],
    "restart_policy": "Always"
  }'
```

### Create a deployment (3 replicas)

```bash
curl -X POST http://localhost:8000/deployments \
  -H "Content-Type: application/json" \
  -d '{
    "name": "api-server",
    "replicas": 3,
    "containers": [{
      "name": "app",
      "image": "nginx:latest",
      "cpu_millicores": 200,
      "memory_mb": 256
    }],
    "labels": {"app": "api-server"}
  }'
```

---

## Scheduling Algorithms

**LeastRequested (default)** — spreads load evenly:
```
score = (cpu_available/cpu_total + mem_available/mem_total) / 2
```

**BinPacking** — packs tightly to free up nodes:
```
score = (cpu_used/cpu_total + mem_used/mem_total) / 2
```

---

## Project Structure

```
container-orchestrator/
├── src/
│   ├── models/
│   │   └── models.py            # Pod, Node, Service, Deployment dataclasses
│   ├── controlplane/
│   │   ├── store.py             # Redis-backed cluster state store
│   │   └── controlplane.py      # Reconcile loop, health monitor, deployment controller
│   ├── scheduler/
│   │   └── scheduler.py         # LeastRequested, BinPacking, node affinity
│   ├── agent/
│   │   └── agent.py             # Node agent — Docker SDK, heartbeat, container watch
│   └── api/
│       └── app.py               # FastAPI — public + internal endpoints
├── frontend/
│   └── src/App.jsx              # React dashboard — nodes, pods, deployments, deploy form
├── tests/
│   └── test_orchestrator.py     # Scheduler, resource, and node tests
├── docker-compose.yml           # Control plane + 2 node agents + frontend
├── Dockerfile
└── requirements.txt
```

---

## License

MIT
