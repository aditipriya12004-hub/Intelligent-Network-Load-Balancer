"use strict";

const $ = id => document.getElementById(id);
let latestServers = [];
let requestHistory = [];
let simulationRunning = false;

function displayAlgorithm(value) {
    return (value || "unknown").replaceAll("_", " ")
        .replace(/\b\w/g, letter => letter.toUpperCase());
}

function formatUptime(seconds) {
    seconds = Math.floor(Number(seconds) || 0);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    return `${hours}h ${minutes}m ${secs}s`;
}

async function api(url, options = {}) {
    const response = await fetch(url, {
        headers: { "Content-Type": "application/json" },
        ...options
    });
    const data = await response.json();
    if (!response.ok) {
        throw new Error(data.error || `Request failed (${response.status})`);
    }
    return data;
}

async function updateDashboard() {
    try {
        const data = await api("/api/status");
        $("connection-label").textContent = "System Connected";
        $("algorithm").textContent = displayAlgorithm(data.algorithm);
        $("total-requests").textContent = Number(data.total_requests || 0).toLocaleString();
        $("active-connections").textContent = data.active_connections ?? 0;
        $("uptime").textContent = formatUptime(data.uptime_seconds);
        $("proxy-address").textContent = data.proxy_address || "Unknown";
        $("last-updated").textContent = new Date().toLocaleTimeString();

        latestServers = data.servers || [];
        renderServers(latestServers);
        renderRequestChart(latestServers);
        renderHealthOverview(latestServers);

        requestHistory.push(Number(data.total_requests || 0));
        if (requestHistory.length > 24) requestHistory.shift();
        renderActivityChart();
    } catch (error) {
        $("connection-label").textContent = "Connection Error";
        console.error("Dashboard update failed:", error);
    }
}

function renderServers(servers) {
    const container = $("server-status");
    container.replaceChildren();

    if (!servers.length) {
        container.textContent = "No backend server information available.";
        return;
    }

    servers.forEach(server => {
        const state = (server.state || "UNKNOWN").toLowerCase();
        const card = document.createElement("article");
        card.className = "server-card";

        const top = document.createElement("div");
        top.className = "server-top";
        const name = document.createElement("h3");
        name.textContent = server.server_id;
        const badge = document.createElement("span");
        badge.className = `health-badge ${state}`;
        badge.textContent = server.state || "UNKNOWN";
        top.append(name, badge);

        const address = document.createElement("p");
        address.className = "server-address";
        address.textContent = server.address;

        const stats = document.createElement("div");
        stats.className = "server-stats";
        [
            ["Requests", server.requests],
            ["Active", server.active_requests],
            ["Weight", server.weight],
            ["Health checks", server.total_checks],
            ["Failures", server.total_failures]
        ].forEach(([label, value]) => {
            const item = document.createElement("div");
            const small = document.createElement("span");
            small.textContent = label;
            const strong = document.createElement("strong");
            strong.textContent = value ?? 0;
            item.append(small, strong);
            stats.append(item);
        });

        card.append(top, address, stats);
        container.append(card);
    });
}

function renderRequestChart(servers) {
    const container = $("request-chart");
    container.replaceChildren();
    const max = Math.max(1, ...servers.map(s => Number(s.requests) || 0));

    servers.forEach(server => {
        const row = document.createElement("div");
        row.className = "chart-row";
        const heading = document.createElement("div");
        heading.className = "chart-label";
        const name = document.createElement("span");
        name.textContent = server.server_id;
        const count = document.createElement("strong");
        count.textContent = `${server.requests || 0} requests`;
        heading.append(name, count);

        const track = document.createElement("div");
        track.className = "chart-track";
        const fill = document.createElement("div");
        fill.className = "chart-fill";
        fill.style.width = `${(Number(server.requests || 0) / max) * 100}%`;
        track.append(fill);
        row.append(heading, track);
        container.append(row);
    });
}

function renderActivityChart() {
    const container = $("activity-chart");
    if (!container) return;

    if (requestHistory.length < 2) {
        container.innerHTML = '<p class="muted">Collecting live request data... The graph will appear shortly.</p>';
        return;
    }

    const values = requestHistory;
    const width = 600;
    const height = 180;
    const padding = 24;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const range = Math.max(1, max - min);

    const points = values.map((value, index) => {
        const x = padding + index * (width - 2 * padding) / (values.length - 1);
        const y = height - padding - ((value - min) / range) * (height - 2 * padding);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");

    const latest = values[values.length - 1];

    container.innerHTML = `
        <div class="activity-chart-summary">
            <span>Latest total requests</span>
            <strong>${latest.toLocaleString()}</strong>
        </div>
        <svg viewBox="0 0 ${width} ${height}" role="img"
             aria-label="Live graph of total requests over time">
            <line x1="${padding}" y1="35" x2="${width-padding}" y2="35" class="graph-grid"/>
            <line x1="${padding}" y1="90" x2="${width-padding}" y2="90" class="graph-grid"/>
            <line x1="${padding}" y1="145" x2="${width-padding}" y2="145" class="graph-grid"/>
            <polyline points="${points}" class="activity-line"/>
        </svg>
        <div class="activity-chart-labels">
            <span>Oldest sample</span>
            <span>Latest sample</span>
        </div>
    `;
}

function renderHealthOverview(servers) {
    const counts = { healthy: 0, down: 0, recovering: 0, unknown: 0 };
    servers.forEach(server => {
        const state = (server.state || "unknown").toLowerCase();
        counts[state] = (counts[state] ?? counts.unknown) + 1;
    });

    $("health-overview").innerHTML = Object.entries(counts).map(([name, count]) => `
        <div class="health-stat">
            <span class="health-dot ${name}"></span>
            <span>${name[0].toUpperCase() + name.slice(1)}</span>
            <strong>${count}</strong>
        </div>
    `).join("");
}

async function loadAlgorithms() {
    try {
        const data = await api("/api/algorithms");
        $("algorithm-select").value = data.active;
    } catch (error) {
        $("algorithm-message").textContent = error.message;
    }
}

async function applyAlgorithm() {
    const button = $("apply-algorithm");
    const message = $("algorithm-message");
    button.disabled = true;
    message.textContent = "Applying...";

    try {
        const data = await api("/api/algorithm", {
            method: "POST",
            body: JSON.stringify({ algorithm: $("algorithm-select").value })
        });
        message.textContent = data.message || "Algorithm updated.";
        await updateDashboard();
    } catch (error) {
        message.textContent = error.message;
    } finally {
        button.disabled = false;
    }
}

function showSimulationMessage(message, error = false) {
    const element = $("simulation-message");
    element.textContent = message;
    element.classList.toggle("error-message", error);
}

function addResultRow(number, item) {
    const body = $("simulation-results");
    const empty = body.querySelector(".empty-cell");
    if (empty) body.replaceChildren();

    const row = document.createElement("tr");
    const response = item.response || {};
    const values = [
        `#${number}`,
        response.server_id || "—",
        response.address || "—",
        response.request_number ?? "—",
        item.success ? "SUCCESS" : (item.error || "FAILED")
    ];

    values.forEach((value, index) => {
        const cell = document.createElement("td");
        cell.textContent = value;
        if (index === 4) {
            cell.className = item.success ? "result-success" : "result-failed";
        }
        row.append(cell);
    });
    body.prepend(row);

    while (body.children.length > 100) body.lastElementChild.remove();
}

function resetSimulation() {
    $("sim-requested").textContent = "0";
    $("sim-succeeded").textContent = "0";
    $("sim-failed").textContent = "0";
    $("simulation-results").innerHTML =
        '<tr><td colspan="5" class="empty-cell">Sending requests...</td></tr>';
}

async function runSimulation() {
    if (simulationRunning) return;

    const selection = $("request-count").value;
    const count = selection === "custom"
        ? Number($("custom-count").value)
        : Number(selection);

    if (!Number.isInteger(count) || count < 1 || count > 100) {
        showSimulationMessage("Enter a whole number between 1 and 100.", true);
        return;
    }

    simulationRunning = true;
    $("run-simulation").disabled = true;
    $("send-single").disabled = true;
    resetSimulation();
    $("sim-requested").textContent = count;
    showSimulationMessage(`Sending ${count} real requests through the proxy...`);

    try {
        const data = await api("/api/simulate", {
            method: "POST",
            body: JSON.stringify({ count })
        });

        $("sim-succeeded").textContent = data.succeeded;
        $("sim-failed").textContent = data.failed;

        $("simulation-results").replaceChildren();
        data.results.forEach(item => addResultRow(item.request, item));

        showSimulationMessage(
            `Simulation complete: ${data.succeeded} succeeded, ${data.failed} failed.`,
            data.failed > 0
        );
        await updateDashboard();
    } catch (error) {
        showSimulationMessage(`Simulation error: ${error.message}`, true);
    } finally {
        simulationRunning = false;
        $("run-simulation").disabled = false;
        $("send-single").disabled = false;
    }
}

async function sendSingleRequest() {
    if (simulationRunning) return;

    simulationRunning = true;
    $("send-single").disabled = true;
    $("run-simulation").disabled = true;
    resetSimulation();
    $("sim-requested").textContent = "1";
    showSimulationMessage("Sending one real request...");

    try {
        const data = await api("/api/request", {
            method: "POST",
            body: JSON.stringify({ message: `Dashboard manual request ${Date.now()}` })
        });

        $("sim-succeeded").textContent = "1";
        $("sim-failed").textContent = "0";
        addResultRow(1, { success: true, response: data.response });
        showSimulationMessage(`Request handled by ${data.response.server_id}.`);
        await updateDashboard();
    } catch (error) {
        $("sim-failed").textContent = "1";
        showSimulationMessage(error.message, true);
    } finally {
        simulationRunning = false;
        $("send-single").disabled = false;
        $("run-simulation").disabled = false;
    }
}

async function loadPerformanceResults() {
    const container = $("performance-chart");
    try {
        const response = await fetch("/static/performance_results.json");
        if (!response.ok) throw new Error("Benchmark results unavailable");
        const result = await response.json();

        const cards = [
            ["Sequential throughput", `${Number(result.sequential_throughput_rps).toLocaleString()} req/s`],
            ["Concurrent throughput", `${Number(result.concurrent_throughput_rps).toLocaleString()} req/s`],
            ["Average latency", `${result.sequential_average_latency_ms} ms`],
            ["P95 latency", `${result.sequential_p95_latency_ms} ms`]
        ];

        container.innerHTML = `
            <div class="benchmark-grid">
                ${cards.map(([label, value]) => `
                    <div class="benchmark-card"><span>${label}</span><strong>${value}</strong></div>
                `).join("")}
            </div>
            <p class="hint">Recorded benchmark: ${result.sequential_requests} sequential and
            ${result.concurrent_requests} concurrent requests using ${result.max_workers} workers.
            These are historical test results, not live measurements.</p>
        `;
    } catch (error) {
        container.textContent = "Recorded benchmark results are unavailable.";
        console.error(error);
    }
}

$("apply-algorithm").addEventListener("click", applyAlgorithm);
$("run-simulation").addEventListener("click", runSimulation);
$("send-single").addEventListener("click", sendSingleRequest);
$("request-count").addEventListener("change", event => {
    $("custom-field").hidden = event.target.value !== "custom";
});

updateDashboard();
loadAlgorithms();
loadPerformanceResults();
setInterval(updateDashboard, 2000);
