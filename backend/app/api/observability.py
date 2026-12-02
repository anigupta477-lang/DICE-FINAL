"""Observability REST, WebSocket, and self-contained HTML dashboard endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.websockets import WebSocketDisconnected

router = APIRouter(tags=["observability"])


def _get_collector_and_jm(source: Request | WebSocket) -> tuple[Any, Any]:
    state = source.app.state
    return state.observability, getattr(state, "job_manager", None)


@router.get("/api/observability/metrics")
async def get_observability_metrics(request: Request) -> JSONResponse:
    """Return the current real-time MetricsSnapshot."""
    collector, job_manager = _get_collector_and_jm(request)
    return JSONResponse(status_code=200, content=collector.snapshot(job_manager=job_manager))


@router.get("/api/observability/events")
async def get_observability_events(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    errors_only: bool = Query(default=False),
) -> JSONResponse:
    """Return recent recorded application events (newest first)."""
    collector, _ = _get_collector_and_jm(request)
    return JSONResponse(
        status_code=200,
        content=collector.get_events(limit=limit, errors_only=errors_only),
    )


@router.websocket("/ws/observability")
async def observability_websocket(websocket: WebSocket) -> None:
    """Stream real-time observability events and 1-second heartbeat snapshots."""
    await websocket.accept()
    collector, job_manager = _get_collector_and_jm(websocket)
    sub = collector.subscribe()
    _, queue = sub

    try:
        await websocket.send_json(
            {
                "type": "metrics_snapshot",
                "data": collector.snapshot(job_manager=job_manager),
            }
        )
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=1.0)
                await websocket.send_json(message)
            except asyncio.TimeoutError:
                await websocket.send_json(
                    {
                        "type": "metrics_snapshot",
                        "data": collector.snapshot(job_manager=job_manager),
                    }
                )
    except (WebSocketDisconnect, WebSocketDisconnected):
        pass
    except Exception:
        pass
    finally:
        collector.unsubscribe(sub)


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>DICE Backend Observability</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #131a26;
    --panel-alt: #182132;
    --border: #253248;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --accent: #38bdf8;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
    --ws: #a855f7;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 14px;
    line-height: 1.45;
  }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 20px; }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 18px;
  }
  .title { display: flex; align-items: center; gap: 10px; }
  .title h1 { margin: 0; font-size: 18px; font-weight: 600; letter-spacing: 0.2px; }
  .badge {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px;
    border-radius: 999px; font-size: 12px; font-weight: 500;
    background: var(--panel-alt); border: 1px solid var(--border); color: var(--muted);
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--warn); }
  .dot.live { background: var(--ok); box-shadow: 0 0 8px var(--ok); }
  .meta { display: flex; gap: 16px; color: var(--muted); font-size: 12px; font-family: var(--mono); }
  .kpis {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 16px;
  }
  @media (max-width: 900px) { .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 520px) { .kpis { grid-template-columns: 1fr; } }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
  }
  .card-label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.5px; }
  .card-val { font-size: 26px; font-weight: 700; margin: 6px 0 4px; font-family: var(--mono); }
  .card-sub { color: var(--muted); font-size: 12px; font-family: var(--mono); }
  .grid-2 { display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; margin-bottom: 16px; }
  @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
  .panel-head {
    display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px;
  }
  .panel-title { font-size: 14px; font-weight: 600; }
  .filters { display: flex; gap: 6px; }
  .btn {
    background: var(--panel-alt); color: var(--muted); border: 1px solid var(--border);
    border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer;
  }
  .btn.active { color: var(--text); border-color: var(--accent); background: rgba(56,189,248,0.12); }
  table { width: 100%; border-collapse: collapse; font-size: 12px; font-family: var(--mono); }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; }
  .num { text-align: right; }
  .pill {
    display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }
  .pill-http { background: rgba(56,189,248,0.15); color: var(--accent); }
  .pill-ws { background: rgba(168,85,247,0.15); color: var(--ws); }
  .pill-ok { background: rgba(34,197,94,0.15); color: var(--ok); }
  .pill-err { background: rgba(239,68,68,0.18); color: var(--err); }
  .empty { color: var(--muted); text-align: center; padding: 24px 8px; font-size: 13px; }
  .scroll-box { max-height: 300px; overflow-y: auto; }
  svg { width: 100%; height: 180px; display: block; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="title">
      <h1>DICE Backend Observability</h1>
      <span class="badge"><span id="conn-dot" class="dot"></span><span id="conn-text">Connecting...</span></span>
    </div>
    <div class="meta">
      <span id="meta-service">service: dice-backend</span>
      <span id="meta-uptime">uptime: 0s</span>
      <span id="meta-updated">updated: --</span>
    </div>
  </header>

  <section class="kpis">
    <div class="card">
      <div class="card-label">Requests / Min (RPM)</div>
      <div class="card-val" id="kpi-rpm">0</div>
      <div class="card-sub" id="kpi-total">total: 0 (0 http / 0 ws)</div>
    </div>
    <div class="card">
      <div class="card-label">Error Rate &amp; Failures</div>
      <div class="card-val" id="kpi-err-rate">0.0%</div>
      <div class="card-sub" id="kpi-err-count">0 total errors (0 in 60s)</div>
    </div>
    <div class="card">
      <div class="card-label">Avg &amp; P95 Latency</div>
      <div class="card-val" id="kpi-lat">0.0 ms</div>
      <div class="card-sub" id="kpi-lat-sub">p50: 0.0 / p99: 0.0 / max: 0.0 ms</div>
    </div>
    <div class="card">
      <div class="card-label">Active Users / Devices</div>
      <div class="card-val" id="kpi-users">0</div>
      <div class="card-sub" id="kpi-users-sub">0 ws clients / 0 http devices</div>
    </div>
  </section>

  <section class="grid-2">
    <div class="card">
      <div class="panel-head">
        <div class="panel-title">Traffic &amp; Errors (Last 15 Minutes)</div>
        <div class="card-sub">1m buckets</div>
      </div>
      <svg id="chart" viewBox="0 0 600 180" preserveAspectRatio="none"></svg>
    </div>

    <div class="card">
      <div class="panel-head">
        <div class="panel-title">Endpoint Breakdown</div>
        <div class="card-sub" id="ep-count">0 endpoints</div>
      </div>
      <div class="scroll-box">
        <table>
          <thead>
            <tr><th>Endpoint</th><th class="num">Req</th><th class="num">Err</th><th class="num">Avg</th><th class="num">P95</th></tr>
          </thead>
          <tbody id="ep-body">
            <tr><td colspan="5" class="empty">Waiting for live application activity...</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>

  <section class="card">
    <div class="panel-head">
      <div class="panel-title">Live Activity Stream</div>
      <div class="filters">
        <button class="btn active" data-filter="all">All</button>
        <button class="btn" data-filter="http">HTTP</button>
        <button class="btn" data-filter="ws">WS</button>
        <button class="btn" data-filter="errors">Errors Only</button>
      </div>
    </div>
    <div class="scroll-box">
      <table>
        <thead>
          <tr><th>Time</th><th>Channel</th><th>Target</th><th>Status</th><th class="num">Latency</th><th>Device</th></tr>
        </thead>
        <tbody id="log-body">
          <tr><td colspan="6" class="empty">Waiting for live application activity...</td></tr>
        </tbody>
      </table>
    </div>
  </section>
</div>

<script>
(function () {
  let latestSnapshot = null;
  let activeFilter = "all";
  let ws = null;
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  document.querySelectorAll(".btn[data-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeFilter = btn.dataset.filter;
      document.querySelectorAll(".btn[data-filter]").forEach((b) => b.classList.toggle("active", b === btn));
      if (latestSnapshot) renderEvents(latestSnapshot.recentEvents || []);
    });
  });

  function setStatus(live, label) {
    $("conn-dot").classList.toggle("live", live);
    $("conn-text").textContent = label;
  }

  function renderChart(timeline) {
    const svg = $("chart");
    if (!timeline || !timeline.length) {
      svg.innerHTML = "";
      return;
    }
    const W = 600, H = 180, padB = 22, padT = 10;
    const maxReq = Math.max(1, ...timeline.map((b) => b.requests));
    const slotW = W / timeline.length;
    const barW = Math.max(8, slotW - 8);
    let html = "";
    timeline.forEach((b, i) => {
      const x = i * slotW + (slotW - barW) / 2;
      const h = ((H - padB - padT) * b.requests) / maxReq;
      const y = H - padB - h;
      const errH = b.requests > 0 ? (h * b.errors) / b.requests : 0;
      const errY = H - padB - errH;
      html += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="3" fill="#38bdf8" opacity="0.82"></rect>`;
      if (errH > 0) {
        html += `<rect x="${x.toFixed(1)}" y="${errY.toFixed(1)}" width="${barW.toFixed(1)}" height="${errH.toFixed(1)}" rx="2" fill="#ef4444"></rect>`;
      }
      if (i % 3 === 0 || i === timeline.length - 1) {
        const label = (b.minute || "").slice(11, 16);
        html += `<text x="${(x + barW / 2).toFixed(1)}" y="${H - 5}" text-anchor="middle" fill="#8b9bb4" font-size="10" font-family="monospace">${esc(label)}</text>`;
      }
    });
    svg.innerHTML = html;
  }

  function renderEndpoints(endpoints) {
    const body = $("ep-body");
    $("ep-count").textContent = `${endpoints.length} endpoints`;
    if (!endpoints.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Waiting for live application activity...</td></tr>';
      return;
    }
    body.innerHTML = endpoints.map((ep) => `
      <tr>
        <td><span class="pill ${ep.channel === "ws" ? "pill-ws" : "pill-http"}">${esc(ep.channel.toUpperCase())}</span> ${esc(ep.key)}</td>
        <td class="num">${ep.count}</td>
        <td class="num">${ep.errors}</td>
        <td class="num">${ep.avgLatencyMs.toFixed(1)}ms</td>
        <td class="num">${ep.p95LatencyMs.toFixed(1)}ms</td>
      </tr>
    `).join("");
  }

  function renderEvents(events) {
    const body = $("log-body");
    const filtered = events.filter((ev) => {
      if (activeFilter === "http") return ev.channel === "http";
      if (activeFilter === "ws") return ev.channel === "ws";
      if (activeFilter === "errors") return !!ev.isError;
      return true;
    });
    if (!filtered.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">Waiting for live application activity...</td></tr>';
      return;
    }
    body.innerHTML = filtered.slice(0, 100).map((ev) => `
      <tr>
        <td>${esc((ev.timestamp || "").slice(11, 19))}</td>
        <td><span class="pill ${ev.channel === "ws" ? "pill-ws" : "pill-http"}">${esc(ev.channel.toUpperCase())}</span></td>
        <td>${esc(ev.method)} ${esc(ev.path)}${ev.channel === "ws" ? " (" + esc(ev.route) + ")" : ""}</td>
        <td><span class="pill ${ev.isError ? "pill-err" : "pill-ok"}">${esc(ev.status)}</span></td>
        <td class="num">${Number(ev.latencyMs || 0).toFixed(2)}ms</td>
        <td>${esc(ev.deviceId)}</td>
      </tr>
    `).join("");
  }

  function renderSnapshot(snap) {
    if (!snap) return;
    latestSnapshot = snap;
    $("meta-service").textContent = `service: ${snap.service}`;
    $("meta-uptime").textContent = `uptime: ${Math.floor(snap.uptimeSeconds || 0)}s`;
    $("meta-updated").textContent = `updated: ${(snap.timestamp || "").slice(11, 19)}Z`;

    const t = snap.traffic || {};
    const e = snap.errors || {};
    const l = snap.latency || {};
    const u = snap.activeUsers || {};

    $("kpi-rpm").textContent = String(t.requestsPerMinute ?? 0);
    $("kpi-total").textContent = `total: ${t.totalRequests ?? 0} (${t.httpRequests ?? 0} http / ${t.wsCommands ?? 0} ws)`;

    $("kpi-err-rate").textContent = `${Number(e.errorRatePercent ?? 0).toFixed(1)}%`;
    $("kpi-err-count").textContent = `${e.totalErrors ?? 0} total errors (${e.recentErrors ?? 0} in 60s)`;

    $("kpi-lat").textContent = `${Number(l.avgMs ?? 0).toFixed(1)} / ${Number(l.p95Ms ?? 0).toFixed(1)} ms`;
    $("kpi-lat-sub").textContent = `p50: ${Number(l.p50Ms ?? 0).toFixed(1)} / p99: ${Number(l.p99Ms ?? 0).toFixed(1)} / max: ${Number(l.maxMs ?? 0).toFixed(1)} ms`;

    $("kpi-users").textContent = String(u.totalActive ?? 0);
    $("kpi-users-sub").textContent = `${u.connectedWsClients ?? 0} ws clients / ${u.activeHttpDevices ?? 0} http devices`;

    renderChart(t.timeline || []);
    renderEndpoints(snap.endpoints || []);
    renderEvents(snap.recentEvents || []);
  }

  async function pollMetrics() {
    try {
      const resp = await fetch("/api/observability/metrics");
      if (resp.ok) {
        renderSnapshot(await resp.json());
      }
    } catch (_) {}
  }

  function startFallbackPolling() {
    if (!pollTimer) {
      pollMetrics();
      pollTimer = setInterval(pollMetrics, 2000);
    }
  }

  function stopFallbackPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws/observability`);
    ws.onopen = () => {
      setStatus(true, "WS Live");
      stopFallbackPolling();
    };
    ws.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data);
        if (parsed.type === "metrics_snapshot") {
          renderSnapshot(parsed.data);
        } else if (parsed.type === "event") {
          renderSnapshot(parsed.metrics);
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      setStatus(false, "Polling Fallback");
      startFallbackPolling();
      setTimeout(connectWs, 3000);
    };
    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  }

  connectWs();
})();
</script>
</body>
</html>
"""


@router.get("/observability", response_class=HTMLResponse)
async def get_observability_dashboard() -> HTMLResponse:
    """Serve the self-contained real-time observability HTML dashboard."""
    return HTMLResponse(status_code=200, content=_DASHBOARD_HTML)
