from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class NodeStatus(str, Enum):
    READY    = "ready"
    NOTREADY = "not_ready"
    UNKNOWN  = "unknown"


class PodPhase(str, Enum):
    PENDING   = "pending"
    RUNNING   = "running"
    SUCCEEDED = "succeeded"
    FAILED    = "failed"
    UNKNOWN   = "unknown"


class RestartPolicy(str, Enum):
    ALWAYS    = "Always"
    ONFAILURE = "OnFailure"
    NEVER     = "Never"


@dataclass
class ResourceRequirements:
    cpu_millicores: int = 100       # 1000 = 1 full CPU core
    memory_mb: int = 128            # MB


@dataclass
class ContainerSpec:
    image: str
    name: str
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    ports: list[int] = field(default_factory=list)
    resources: ResourceRequirements = field(default_factory=ResourceRequirements)


@dataclass
class PodSpec:
    name: str
    namespace: str
    containers: list[ContainerSpec]
    restart_policy: RestartPolicy = RestartPolicy.ALWAYS
    labels: dict[str, str] = field(default_factory=dict)
    node_selector: Optional[str] = None  # pin to specific node


@dataclass
class Pod:
    pod_id: str
    spec: PodSpec
    phase: PodPhase = PodPhase.PENDING
    node_id: Optional[str] = None
    container_ids: dict[str, str] = field(default_factory=dict)  # name -> docker container id
    created_at: datetime = field(default_factory=datetime.utcnow)
    scheduled_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    message: str = ""
    restart_count: int = 0

    @property
    def total_cpu(self) -> int:
        return sum(c.resources.cpu_millicores for c in self.spec.containers)

    @property
    def total_memory(self) -> int:
        return sum(c.resources.memory_mb for c in self.spec.containers)


@dataclass
class NodeResources:
    cpu_millicores_total: int = 4000
    cpu_millicores_used: int = 0
    memory_mb_total: int = 8192
    memory_mb_used: int = 0

    @property
    def cpu_available(self) -> int:
        return self.cpu_millicores_total - self.cpu_millicores_used

    @property
    def memory_available(self) -> int:
        return self.memory_mb_total - self.memory_mb_used

    @property
    def cpu_percent(self) -> float:
        return round(self.cpu_millicores_used / self.cpu_millicores_total * 100, 1)

    @property
    def memory_percent(self) -> float:
        return round(self.memory_mb_used / self.memory_mb_total * 100, 1)


@dataclass
class Node:
    node_id: str
    hostname: str
    address: str           # IP address of the node agent
    port: int = 8001       # node agent HTTP port
    status: NodeStatus = NodeStatus.UNKNOWN
    resources: NodeResources = field(default_factory=NodeResources)
    labels: dict[str, str] = field(default_factory=dict)
    pod_ids: list[str] = field(default_factory=list)
    last_heartbeat: Optional[datetime] = None
    registered_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def agent_url(self) -> str:
        return f"http://{self.address}:{self.port}"

    def can_schedule(self, pod: Pod) -> bool:
        return (
            self.status == NodeStatus.READY
            and self.resources.cpu_available >= pod.total_cpu
            and self.resources.memory_available >= pod.total_memory
        )


@dataclass
class Service:
    """
    A named stable endpoint that load-balances across matching pods.
    Pods are matched by label selectors.
    """
    service_id: str
    name: str
    namespace: str
    selector: dict[str, str]     # match pods with these labels
    port: int
    target_port: int
    pod_ids: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.utcnow)


@dataclass
class Deployment:
    """
    Manages a desired number of pod replicas.
    Recreates pods if they die, rolls out updates.
    """
    deployment_id: str
    name: str
    namespace: str
    replicas: int
    pod_spec: PodSpec
    labels: dict[str, str] = field(default_factory=dict)
    pod_ids: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def ready_replicas(self) -> int:
        return len(self.pod_ids)
