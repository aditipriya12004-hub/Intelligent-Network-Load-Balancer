# Intelligent Network Load Balancer

> **ACN Project** — An intelligent, algorithm-driven reverse proxy with real-time monitoring.

---

## Overview

This project implements a **production-style network load balancer** that distributes incoming HTTP traffic across a pool of backend servers. It supports multiple load-balancing algorithms, automatic health monitoring with failover, live connection tracking, and a web-based dashboard for real-time metrics.

---

## Project Structure

```
Intelligent-Network-Load-Balancer/
├── load_balancer/
│   ├── __init__.py
│   ├── proxy.py              # Reverse proxy — routes requests to backends
│   ├── algorithms.py         # Round Robin, Weighted RR, Least Connections, IP Hash, Random
│   ├── health_monitor.py     # Periodic health checks + failover logic
│   └── connection_manager.py # Tracks live connections & exposes metrics
│
├── backend_servers/
│   ├── __init__.py
│   ├── server.py             # Simulated Flask backend server
│   └── config.py             # Host, port, weight, health-check config
│
├── dashboard/
│   ├── __init__.py
│   ├── app.py                # Flask dashboard REST API
│   ├── templates/
│   │   └── index.html        # Dashboard HTML
│   └── static/
│       ├── style.css         # Dark-theme stylesheet
│       └── script.js         # Frontend polling & chart rendering
│
├── tests/
│   ├── __init__.py
│   ├── test_algorithms.py    # Unit tests for all LB algorithms
│   ├── test_failover.py      # Integration tests for failover behaviour
│   └── test_performance.py   # Benchmarking and throughput tests
│
├── results/                  # Experiment outputs, plots, CSVs
├── docs/                     # Architecture diagrams and reports
├── main.py                   # Application entry point
├── requirements.txt
├── README.md
└── .gitignore
```

---

## Features (planned)

| Feature | Module |
|---|---|
| Round Robin | `algorithms.py` |
| Weighted Round Robin | `algorithms.py` |
| Least Connections | `algorithms.py` |
| IP Hash | `algorithms.py` |
| Random | `algorithms.py` |
| Active health checks | `health_monitor.py` |
| Automatic failover | `health_monitor.py` |
| Connection tracking | `connection_manager.py` |
| HTTP reverse proxy | `proxy.py` |
| Real-time dashboard | `dashboard/app.py` |
| Matplotlib charts | `dashboard/app.py` |

---

## Requirements

- Python 3.11+
- Flask 3.x
- Matplotlib 3.x
- requests 2.x

Install dependencies:

```bash
pip install -r requirements.txt
```

---

## Quick Start

```bash
# 1. Activate your virtual environment
source venv/bin/activate          # macOS / Linux
# venv\Scripts\activate           # Windows

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the load balancer (after implementation)
python main.py
```

---

## Phase 1 — Starting the Backend TCP Servers

The three backend servers use **raw TCP sockets** (not HTTP/Flask).
They bind to `127.0.0.1` on ports 8001, 8002, 8003.

### Start all three servers together

```bash
python -m backend_servers.server
```

You should see:

```
[backend_servers] All servers running. Press Ctrl-C to stop.
  • server-1  →  127.0.0.1:8001
  • server-2  →  127.0.0.1:8002
  • server-3  →  127.0.0.1:8003
```

### Manual smoke-test with netcat / telnet

```bash
# Using netcat (macOS / Linux)
echo "hello" | nc 127.0.0.1 8001

# Expected response (JSON):
# {"server_id": "server-1", "address": "127.0.0.1:8001", "weight": 3,
#  "request_number": 1, "echo": "hello", "active_conns": 1,
#  "timestamp": "...", "client": "127.0.0.1:..."}
```

### Manual smoke-test with Python

```python
import socket, json

def ping(port, msg="hello"):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((msg + "\n").encode())
        return json.loads(s.recv(4096).split(b"\n")[0])

print(ping(8001))
print(ping(8002))
print(ping(8003))
```

### Server configuration (`backend_servers/config.py`)

| Server ID | Host      | Port | Weight |
|-----------|-----------|------|--------|
| server-1  | 127.0.0.1 | 8001 | 3      |
| server-2  | 127.0.0.1 | 8002 | 2      |
| server-3  | 127.0.0.1 | 8003 | 1      |

Weight is used by weighted load-balancing algorithms in Phase 2.

---

## Phase 2 — Running the Full Stack

### Step 1 — Start the backend servers (terminal 1)

```bash
source venv/bin/activate
python -m backend_servers.server
```

Expected output:
```
[backend_servers] All servers running. Press Ctrl-C to stop.
  • server-1  →  127.0.0.1:8001
  • server-2  →  127.0.0.1:8002
  • server-3  →  127.0.0.1:8003
```

### Step 2 — Start the load balancer (terminal 2)

```bash
source venv/bin/activate
python main.py
```

Expected output:
```
╔══════════════════════════════════════════════╗
║   Intelligent Network Load Balancer v0.2     ║
╠══════════════════════════════════════════════╣
║  Proxy  : 127.0.0.1:9000                     ║
║  Algo   : Round Robin                        ║
║  Backends:                                   ║
║    server-1  127.0.0.1:8001  weight=3        ║
║    server-2  127.0.0.1:8002  weight=2        ║
║    server-3  127.0.0.1:8003  weight=1        ║
╠══════════════════════════════════════════════╣
║  Press Ctrl-C to stop                        ║
╚══════════════════════════════════════════════╝
```

### Step 3 — Send test requests through the proxy (terminal 3)

```bash
# Using netcat — observe Round Robin cycling across all three servers
for i in 1 2 3 4 5 6; do echo "request-$i" | nc 127.0.0.1 9000; done
```

```python
# Using Python
import socket, json

def ping(msg):
    with socket.create_connection(("127.0.0.1", 9000), timeout=5) as s:
        s.sendall((msg + "\n").encode())
        return json.loads(s.recv(4096).split(b"\n")[0])

for i in range(6):
    r = ping(f"hello-{i}")
    print(r["server_id"], r["echo"])
# server-1 hello-0
# server-2 hello-1
# server-3 hello-2
# server-1 hello-3
# server-2 hello-4
# server-3 hello-5
```

### Proxy Architecture (Phase 2)

```
Client ──TCP──► ProxyServer :9000
                     │  Round Robin select
              ┌──────┼──────┐
              ▼      ▼      ▼
         :8001    :8002   :8003
        server-1 server-2 server-3
```

---

## Running Tests

```bash
pytest tests/ -v
```

---

## Architecture

```
Client Requests
       │
       ▼
  ┌─────────┐      health checks     ┌───────────────┐
  │  Proxy  │◄──────────────────────►│HealthMonitor  │
  └────┬────┘                        └───────────────┘
       │  algorithm selects server
       │
  ┌────▼────────────────────────────┐
  │         Backend Pool            │
  │  ┌────────┐  ┌────────┐  ...   │
  │  │Server 1│  │Server 2│        │
  │  └────────┘  └────────┘        │
  └─────────────────────────────────┘
       │
  ┌────▼──────────────┐
  │ ConnectionManager │  ──► Dashboard (Flask + Matplotlib)
  └───────────────────┘
```

---

## License

MIT — see `docs/` for full details.

