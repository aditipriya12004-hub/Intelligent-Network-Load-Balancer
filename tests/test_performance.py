
"""
Performance benchmarks for all three load-balancing algorithms.
Uses isolated TCP ports so tests do not interfere with live deployment.
"""

import json
import socket
import time
import statistics
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from backend_servers.config import ENCODING, LINE_TERMINATOR, ServerConfig
from backend_servers.server import BackendServer
from load_balancer.proxy import ProxyServer


BACKEND_PORTS = [19501, 19502, 19503]
PROXY_PORT = 19500

ALGORITHMS = [
    "round_robin",
    "weighted_round_robin",
    "least_connections",
]

SEQUENTIAL_REQUESTS = 100
CONCURRENT_REQUESTS = 100
MAX_WORKERS = 10


def send_request(message):
    """Send one request through the benchmark proxy."""

    with socket.create_connection(
        ("127.0.0.1", PROXY_PORT), timeout=10
    ) as sock:
        sock.settimeout(10)
        payload = (message + LINE_TERMINATOR).encode(ENCODING)
        sock.sendall(payload)

        data = b""
        newline = LINE_TERMINATOR.encode(ENCODING)

        while newline not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk

        if newline not in data:
            raise RuntimeError("Incomplete response from proxy")

        return json.loads(data.split(newline, 1)[0].decode(ENCODING))


class TestPerformance:

    @classmethod
    def setup_class(cls):
        """Start isolated backend servers."""

        cls.configs = [
            ServerConfig(
                server_id=f"perf-server-{i + 1}",
                host="127.0.0.1",
                port=BACKEND_PORTS[i],
                weight=3 - i,
            )
            for i in range(3)
        ]

        cls.backends = [BackendServer(config) for config in cls.configs]

        for backend in cls.backends:
            backend.start()

        time.sleep(0.3)

    @classmethod
    def teardown_class(cls):
        """Stop benchmark backends."""

        for backend in cls.backends:
            backend.stop()

    def run_algorithm_benchmark(self, algorithm):
        """Run identical workloads using one algorithm."""

        proxy = ProxyServer(
            host="127.0.0.1",
            port=PROXY_PORT,
            servers=self.configs,
            algorithm=algorithm,
        )

        proxy.start()
        time.sleep(0.2)

        try:
            results = {
                "algorithm": algorithm,
                "sequential_requests": SEQUENTIAL_REQUESTS,
                "concurrent_requests": CONCURRENT_REQUESTS,
                "max_workers": MAX_WORKERS,
            }

            # Sequential benchmark
            latencies = []
            start = time.perf_counter()

            for i in range(SEQUENTIAL_REQUESTS):
                request_start = time.perf_counter()
                response = send_request(f"{algorithm}-sequential-{i}")
                request_end = time.perf_counter()

                assert "server_id" in response
                latencies.append((request_end - request_start) * 1000)

            elapsed = time.perf_counter() - start

            results["sequential_elapsed_seconds"] = round(elapsed, 4)
            results["sequential_throughput_rps"] = round(
                SEQUENTIAL_REQUESTS / elapsed, 2
            )
            results["sequential_average_latency_ms"] = round(
                statistics.mean(latencies), 2
            )
            results["sequential_p95_latency_ms"] = round(
                sorted(latencies)[int(len(latencies) * 0.95) - 1], 2
            )

            # Concurrent benchmark
            start = time.perf_counter()

            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
                futures = [
                    executor.submit(
                        send_request, f"{algorithm}-concurrent-{i}"
                    )
                    for i in range(CONCURRENT_REQUESTS)
                ]
                responses = [future.result() for future in futures]

            elapsed = time.perf_counter() - start

            assert len(responses) == CONCURRENT_REQUESTS
            assert all("server_id" in response for response in responses)

            results["concurrent_elapsed_seconds"] = round(elapsed, 4)
            results["concurrent_throughput_rps"] = round(
                CONCURRENT_REQUESTS / elapsed, 2
            )
            results["successful_concurrent_requests"] = len(responses)

            # Request counters and backend distribution
            stats = proxy.stats()
            results["total_requests_recorded"] = (
                proxy.manager.total_requests
            )

            results["per_server_requests"] = proxy.manager.per_server_requests()

            assert results["total_requests_recorded"] == (
                SEQUENTIAL_REQUESTS + CONCURRENT_REQUESTS
            )

            return results

        finally:
            proxy.stop()
            time.sleep(0.2)

    def test_performance_benchmark(self):
        """Compare all three algorithms under the same workload."""

        all_results = {
            "benchmark_configuration": {
                "sequential_requests": SEQUENTIAL_REQUESTS,
                "concurrent_requests": CONCURRENT_REQUESTS,
                "max_workers": MAX_WORKERS,
                "backend_weights": [3, 2, 1],
            },
            "algorithms": [],
        }

        for algorithm in ALGORITHMS:
            print(f"\nBenchmarking: {algorithm}")

            result = self.run_algorithm_benchmark(algorithm)
            all_results["algorithms"].append(result)

            print(
                f"Sequential throughput: "
                f"{result['sequential_throughput_rps']} requests/sec"
            )
            print(
                f"Concurrent throughput: "
                f"{result['concurrent_throughput_rps']} requests/sec"
            )

        results_dir = Path("results")
        results_dir.mkdir(exist_ok=True)

        output_file = results_dir / "performance_results.json"

        with output_file.open("w", encoding="utf-8") as file:
            json.dump(all_results, file, indent=4)

        print("\n========== ALGORITHM COMPARISON ==========")

        for result in all_results["algorithms"]:
            print(f"\nAlgorithm: {result['algorithm']}")
            print(
                f"Sequential throughput: "
                f"{result['sequential_throughput_rps']} requests/sec"
            )
            print(
                f"Concurrent throughput: "
                f"{result['concurrent_throughput_rps']} requests/sec"
            )
            print(
                f"Average latency: "
                f"{result['sequential_average_latency_ms']} ms"
            )
            print(
                f"P95 latency: "
                f"{result['sequential_p95_latency_ms']} ms"
            )
            print(
                f"Backend distribution: "
                f"{result['per_server_requests']}"
            )

        print(f"\nResults saved to: {output_file}")
        print("==========================================")
