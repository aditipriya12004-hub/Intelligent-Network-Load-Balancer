# Intelligent Network Load Balancer

## 1. Project Overview

The Intelligent Network Load Balancer is a Python-based application that distributes incoming TCP client requests across multiple backend servers.

It uses different load-balancing algorithms, continuously monitors backend server health, and automatically avoids unavailable servers. A Flask-based web dashboard displays live system statistics and backend health information.

## 2. Project Objectives

- Distribute incoming client requests across multiple backend servers.
- Implement Round Robin, Weighted Round Robin, and Least Connections algorithms.
- Monitor backend server availability.
- Automatically exclude failed servers from request distribution.
- Restore recovered servers to the available server pool.
- Display live metrics through a web dashboard.
- Evaluate system performance through automated benchmarks.

## 3. Technologies Used

| Technology | Purpose |
|---|---|
| Python | Core implementation |
| TCP Sockets | Client-proxy-backend communication |
| Threading | Concurrent client handling |
| Flask | Web dashboard |
| HTML | Dashboard structure |
| CSS | Dashboard styling |
| JavaScript | Live dashboard updates |
| Matplotlib | Performance graphs |
| Pytest | Automated testing |

## 4. System Architecture

The system consists of three main components:

### 4.1 Backend Servers

Three TCP backend servers are configured:

- Server 1: 127.0.0.1:8001, weight 3
- Server 2: 127.0.0.1:8002, weight 2
- Server 3: 127.0.0.1:8003, weight 1

Each backend accepts client requests forwarded by the proxy and returns a JSON response.

### 4.2 Load Balancer / TCP Proxy

The proxy listens on 127.0.0.1:9000.

It receives client requests, selects an available backend using the configured algorithm, forwards the request, and returns the backend response to the client.

### 4.3 Health Monitor

The health monitor periodically checks backend availability using TCP health-check messages.

It identifies healthy, recovering, and unavailable servers. Unavailable servers are excluded from the healthy backend pool. Recovered servers can return to service after successful health checks.

## 5. Load-Balancing Algorithms

### 5.1 Round Robin

Requests are distributed sequentially across available backend servers.

Example:

Server 1 → Server 2 → Server 3 → Server 1

### 5.2 Weighted Round Robin

Backend servers receive requests according to their configured weights.

The project uses weights of 3, 2, and 1 for Servers 1, 2, and 3 respectively.

This gives higher-capacity servers a larger share of requests.

### 5.3 Least Connections

The proxy selects the backend with the fewest active requests.

This helps distribute work according to current backend activity.

## 6. Web Dashboard

The Flask dashboard is available at:

http://127.0.0.1:5000

It displays:

- Selected load-balancing algorithm.
- Total requests processed.
- Active client connections.
- System uptime.
- Backend server health states.
- Request counts for individual backend servers.
- Performance distribution charts.

The dashboard retrieves live information from the proxy through its API endpoints.

## 7. Performance Testing

The performance benchmark uses isolated TCP ports to avoid interfering with the main application.

The benchmark evaluates:

- Sequential request processing.
- Concurrent request processing.
- Average sequential response latency.
- 95th-percentile sequential response latency.
- Request throughput.

### Recorded Benchmark Results

| Metric | Result |
|---|---:|
| Sequential requests | 100 |
| Concurrent requests | 100 |
| Concurrent workers | 10 |
| Sequential throughput | 2317.40 requests/sec |
| Concurrent throughput | 1960.39 requests/sec |
| Average sequential latency | 0.43 ms |
| P95 sequential latency | 0.71 ms |
| Successful concurrent requests | 100 |

These are measurements from the local test environment, not guaranteed production performance figures.

### Generated Graphs

The following graphs are generated from the benchmark results:

1. `results/throughput_comparison.png`
2. `results/latency_comparison.png`

The raw benchmark data is stored in `results/performance_results.json`.

## 8. Automated Testing

The project uses Pytest for unit and integration testing.

The tests cover:

- Backend server functionality.
- TCP proxy communication.
- Load-balancing algorithms.
- Connection management.
- Health monitoring.
- Automatic failover and recovery.
- Concurrent client connections.
- Performance benchmarking.

### Final Test Results

**95 tests passed in 55.97 seconds.**

No test failures were reported in the final test run.

## 9. Running the Project

Activate the virtual environment:

```bash
source venv/bin/activate
```

Start the backend servers in one terminal:

```bash
python3 -m backend_servers.server
```

Start the load balancer in another terminal:

```bash
python3 main.py --algorithm round_robin
```

Other supported algorithms:

```bash
python3 main.py --algorithm weighted_round_robin
python3 main.py --algorithm least_connections
```

Open the dashboard in a browser:

```text
http://127.0.0.1:5000
```

Run the complete test suite:

```bash
python3 -m pytest -v
```

## 10. Conclusion

The project successfully implements an intelligent TCP load-balancing system with multiple request-distribution algorithms, dynamic backend health monitoring, and automatic failover.

The Flask dashboard provides real-time visibility into system activity, while automated tests validate the main functionality and reliability of the implementation.

Performance benchmarks demonstrate successful sequential and concurrent request processing in the local environment.

The project provides practical experience with TCP socket programming, concurrent processing, load balancing, fault tolerance, monitoring, and performance evaluation in computer networks.