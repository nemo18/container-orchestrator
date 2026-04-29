import { useState, useEffect, useCallback } from "react";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";

const PHASE_COLOR = {
  running:   "#4ade80",
  pending:   "#facc15",
  failed:    "#f87171",
  succeeded: "#60a5fa",
  unknown:   "#9ca3af",
};

const STATUS_COLOR = {
  ready:     "#4ade80",
  not_ready: "#f87171",
  unknown:   "#9ca3af",
};

function usePoll(fetcher, interval = 3000) {
  const [data, setData] = useState(null);
  const fetch_ = useCallback(async () => {
    try { setData(await fetcher()); } catch {}
  }, [fetcher]);
  useEffect(() => {
    fetch_();
    const id = setInterval(fetch_, interval);
    return () => clearInterval(id);
  }, [fetch_, interval]);
  return data;
}

async function apiFetch(path, opts) {
  const res = await fetch(`${API}${path}`, opts);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

function Badge({ label, color }) {
  return (
    <span style={{
      display: "inline-block", padding: "2px 8px", borderRadius: 2,
      fontSize: 11, fontWeight: 700, letterSpacing: 1,
      background: color + "22", color, border: `0.5px solid ${color}55`,
      textTransform: "uppercase",
    }}>{label}</span>
  );
}

function StatCard({ label, value, sub }) {
  return (
    <div style={{ background: "#111", border: "0.5px solid #222", borderRadius: 4, padding: "14px 16px" }}>
      <div style={{ fontSize: 11, color: "#555", letterSpacing: 2, textTransform: "uppercase", marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: 28, fontWeight: 800, fontFamily: "'Syne', sans-serif", color: "#e8e8e8" }}>{value ?? "—"}</div>
      {sub && <div style={{ fontSize: 11, color: "#555", marginTop: 4 }}>{sub}</div>}
    </div>
  );
}

function ResourceBar({ used, total, color = "#7eb8f7" }) {
  const pct = total > 0 ? Math.min(100, Math.round(used / total * 100)) : 0;
  return (
    <div>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 10, color: "#555", marginBottom: 3 }}>
        <span>{used} / {total}</span><span>{pct}%</span>
      </div>
      <div style={{ height: 4, background: "#222", borderRadius: 2, overflow: "hidden" }}>
        <div style={{ width: `${pct}%`, height: "100%", background: pct > 80 ? "#f87171" : color, borderRadius: 2, transition: "width 0.4s" }} />
      </div>
    </div>
  );
}

function NodeCard({ node }) {
  return (
    <div style={{ background: "#111", border: "0.5px solid #222", borderRadius: 4, padding: "14px 16px" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
        <div>
          <div style={{ fontSize: 13, fontWeight: 600, fontFamily: "'Syne', sans-serif", color: "#e8e8e8" }}>{node.hostname}</div>
          <div style={{ fontSize: 10, color: "#555", marginTop: 2 }}>{node.address} · {node.pod_count} pods</div>
        </div>
        <Badge label={node.status} color={STATUS_COLOR[node.status] || "#9ca3af"} />
      </div>
      <div style={{ display: "grid", gap: 8 }}>
        <div>
          <div style={{ fontSize: 10, color: "#555", marginBottom: 4 }}>CPU (millicores)</div>
          <ResourceBar used={node.cpu_used} total={node.cpu_total} color="#7eb8f7" />
        </div>
        <div>
          <div style={{ fontSize: 10, color: "#555", marginBottom: 4 }}>Memory (MB)</div>
          <ResourceBar used={node.memory_used} total={node.memory_total} color="#a78bfa" />
        </div>
      </div>
    </div>
  );
}

function PodRow({ pod, onDelete }) {
  return (
    <tr style={{ borderBottom: "0.5px solid #1a1a1a" }}>
      <td style={{ padding: "10px 8px", fontSize: 12, color: "#e8e8e8", fontFamily: "'Space Mono', monospace" }}>{pod.pod_id}</td>
      <td style={{ padding: "10px 8px", fontSize: 12, color: "#aaa" }}>{pod.name}</td>
      <td style={{ padding: "10px 8px", fontSize: 12, color: "#555" }}>{pod.namespace}</td>
      <td style={{ padding: "10px 8px" }}><Badge label={pod.phase} color={PHASE_COLOR[pod.phase] || "#9ca3af"} /></td>
      <td style={{ padding: "10px 8px", fontSize: 11, color: "#555" }}>{pod.node_id || "—"}</td>
      <td style={{ padding: "10px 8px", fontSize: 11, color: "#555" }}>{pod.restart_count}</td>
      <td style={{ padding: "10px 8px" }}>
        <button onClick={() => onDelete(pod.pod_id)} style={{
          fontFamily: "'Space Mono', monospace", fontSize: 10, padding: "3px 8px",
          background: "transparent", color: "#f87171", border: "0.5px solid #f8717155", borderRadius: 2, cursor: "pointer",
        }}>delete</button>
      </td>
    </tr>
  );
}

function DeployForm({ onDeploy }) {
  const [name, setName] = useState("");
  const [image, setImage] = useState("nginx:latest");
  const [replicas, setReplicas] = useState(2);
  const [cpu, setCpu] = useState(100);
  const [mem, setMem] = useState(128);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState("");

  const submit = async () => {
    if (!name || !image) return;
    setLoading(true);
    try {
      await apiFetch("/deployments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name, namespace: "default", replicas,
          containers: [{ name: "app", image, cpu_millicores: cpu, memory_mb: mem }],
          labels: { app: name },
        }),
      });
      setMsg(`Deployment "${name}" created`);
      setName(""); setImage("nginx:latest");
      onDeploy();
    } catch (e) {
      setMsg("Error: " + e.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ background: "#111", border: "0.5px solid #222", borderRadius: 4, padding: "16px" }}>
      <div style={{ fontSize: 11, color: "#555", letterSpacing: 2, textTransform: "uppercase", marginBottom: 12 }}>New deployment</div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
        <input value={name} onChange={e => setName(e.target.value)} placeholder="name (e.g. web-server)"
          style={{ fontFamily: "'Space Mono', monospace", fontSize: 12, padding: "8px 10px", background: "#0d0d0d", border: "0.5px solid #333", borderRadius: 2, color: "#e8e8e8", outline: "none" }} />
        <input value={image} onChange={e => setImage(e.target.value)} placeholder="image (e.g. nginx:latest)"
          style={{ fontFamily: "'Space Mono', monospace", fontSize: 12, padding: "8px 10px", background: "#0d0d0d", border: "0.5px solid #333", borderRadius: 2, color: "#e8e8e8", outline: "none" }} />
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 8, marginBottom: 12 }}>
        {[["replicas", replicas, setReplicas, 1, 20], ["cpu (millicores)", cpu, setCpu, 50, 4000], ["memory (MB)", mem, setMem, 64, 8192]].map(([lbl, val, set, min, max]) => (
          <label key={lbl} style={{ fontSize: 10, color: "#555", letterSpacing: 1, textTransform: "uppercase" }}>
            {lbl}
            <input type="number" value={val} min={min} max={max} onChange={e => set(+e.target.value)}
              style={{ display: "block", width: "100%", marginTop: 4, fontFamily: "'Space Mono', monospace", fontSize: 12, padding: "6px 8px", background: "#0d0d0d", border: "0.5px solid #333", borderRadius: 2, color: "#e8e8e8", outline: "none" }} />
          </label>
        ))}
      </div>
      <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
        <button onClick={submit} disabled={loading || !name}
          style={{ fontFamily: "'Space Mono', monospace", fontSize: 11, fontWeight: 700, padding: "7px 16px", background: "#e8e8e8", color: "#0d0d0d", border: "none", borderRadius: 2, cursor: "pointer", letterSpacing: 1 }}>
          {loading ? "DEPLOYING..." : "DEPLOY"}
        </button>
        {msg && <span style={{ fontSize: 11, color: msg.startsWith("Error") ? "#f87171" : "#4ade80" }}>{msg}</span>}
      </div>
    </div>
  );
}

export default function App() {
  const [tab, setTab] = useState("overview");
  const cluster  = usePoll(useCallback(() => apiFetch("/cluster"), []), 3000);
  const nodes    = usePoll(useCallback(() => apiFetch("/nodes"), []), 3000);
  const pods     = usePoll(useCallback(() => apiFetch("/pods"), []), 3000);
  const deps     = usePoll(useCallback(() => apiFetch("/deployments"), []), 3000);

  const deletePod = async (id) => {
    await apiFetch(`/pods/${id}`, { method: "DELETE" });
  };

  const tabs = ["overview", "nodes", "pods", "deployments", "deploy"];

  return (
    <div style={{ minHeight: "100vh", background: "#0d0d0d", color: "#e8e8e8", padding: "0" }}>
      <style>{`@import url('https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=Syne:wght@400;600;800&display=swap'); * { box-sizing: border-box; margin: 0; padding: 0; } table { border-collapse: collapse; width: 100%; }`}</style>

      {/* Header */}
      <div style={{ background: "#0d0d0d", borderBottom: "0.5px solid #1e1e1e", padding: "16px 24px", display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div style={{ fontFamily: "'Syne', sans-serif", fontSize: 20, fontWeight: 800, letterSpacing: -0.5 }}>
          nemo<span style={{ color: "#444" }}>ctl</span>
          <span style={{ fontSize: 11, color: "#555", fontFamily: "'Space Mono', monospace", fontWeight: 400, marginLeft: 12, letterSpacing: 1 }}>container orchestrator</span>
        </div>
        {cluster && (
          <div style={{ display: "flex", gap: 16, fontSize: 11, color: "#555", fontFamily: "'Space Mono', monospace" }}>
            <span>{cluster.nodes_ready}/{cluster.nodes_total} nodes</span>
            <span>{cluster.pods_running} running</span>
            <span style={{ color: cluster.pods_failed > 0 ? "#f87171" : "#555" }}>{cluster.pods_failed} failed</span>
          </div>
        )}
      </div>

      {/* Tabs */}
      <div style={{ display: "flex", gap: 0, borderBottom: "0.5px solid #1e1e1e", padding: "0 24px" }}>
        {tabs.map(t => (
          <button key={t} onClick={() => setTab(t)} style={{
            fontFamily: "'Space Mono', monospace", fontSize: 11, letterSpacing: 1, textTransform: "uppercase",
            padding: "12px 16px", background: "transparent", border: "none", cursor: "pointer",
            color: tab === t ? "#e8e8e8" : "#555",
            borderBottom: tab === t ? "2px solid #e8e8e8" : "2px solid transparent",
            marginBottom: -0.5,
          }}>{t}</button>
        ))}
      </div>

      {/* Content */}
      <div style={{ padding: "24px" }}>

        {/* Overview */}
        {tab === "overview" && cluster && (
          <div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 8, marginBottom: 24 }}>
              <StatCard label="Nodes Ready" value={`${cluster.nodes_ready}/${cluster.nodes_total}`} />
              <StatCard label="Pods Running" value={cluster.pods_running} />
              <StatCard label="Pods Pending" value={cluster.pods_pending} sub={cluster.pods_pending > 0 ? "scheduling..." : ""} />
              <StatCard label="Deployments" value={cluster.deployments} />
            </div>
            {nodes && (
              <div>
                <div style={{ fontSize: 11, color: "#555", letterSpacing: 2, textTransform: "uppercase", marginBottom: 12 }}>Cluster nodes</div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 8 }}>
                  {nodes.map(n => <NodeCard key={n.node_id} node={n} />)}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Nodes */}
        {tab === "nodes" && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 8 }}>
            {nodes?.map(n => <NodeCard key={n.node_id} node={n} />)}
          </div>
        )}

        {/* Pods */}
        {tab === "pods" && (
          <div style={{ overflowX: "auto" }}>
            <table>
              <thead>
                <tr style={{ borderBottom: "0.5px solid #222" }}>
                  {["Pod ID", "Name", "Namespace", "Phase", "Node", "Restarts", ""].map(h => (
                    <th key={h} style={{ padding: "8px", fontSize: 10, color: "#555", letterSpacing: 1, textTransform: "uppercase", textAlign: "left", fontWeight: 400 }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {pods?.map(p => <PodRow key={p.pod_id} pod={p} onDelete={deletePod} />)}
              </tbody>
            </table>
            {!pods?.length && <div style={{ fontSize: 13, color: "#555", padding: "2rem 0", textAlign: "center" }}>no pods</div>}
          </div>
        )}

        {/* Deployments */}
        {tab === "deployments" && (
          <div style={{ display: "grid", gap: 8 }}>
            {deps?.map(d => (
              <div key={d.deployment_id} style={{ background: "#111", border: "0.5px solid #222", borderRadius: 4, padding: "14px 16px", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div>
                  <div style={{ fontSize: 14, fontFamily: "'Syne', sans-serif", fontWeight: 600, color: "#e8e8e8" }}>{d.name}</div>
                  <div style={{ fontSize: 11, color: "#555", marginTop: 3 }}>{d.namespace} · {d.deployment_id}</div>
                </div>
                <div style={{ textAlign: "right" }}>
                  <div style={{ fontSize: 20, fontFamily: "'Syne', sans-serif", fontWeight: 800, color: "#e8e8e8" }}>{d.ready_replicas}/{d.replicas}</div>
                  <div style={{ fontSize: 10, color: "#555" }}>replicas ready</div>
                </div>
              </div>
            ))}
            {!deps?.length && <div style={{ fontSize: 13, color: "#555", padding: "2rem 0", textAlign: "center" }}>no deployments</div>}
          </div>
        )}

        {/* Deploy */}
        {tab === "deploy" && (
          <div style={{ maxWidth: 560 }}>
            <DeployForm onDeploy={() => setTab("deployments")} />
          </div>
        )}

      </div>
    </div>
  );
}
