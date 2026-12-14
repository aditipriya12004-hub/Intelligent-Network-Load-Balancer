
"""
Generate algorithm comparison graphs from benchmark results.
"""

import json
from pathlib import Path

import matplotlib.pyplot as plt

RESULTS_DIR = Path(__file__).parent

with open(
    RESULTS_DIR / "performance_results.json",
    "r",
    encoding="utf-8"
) as file:
    data = json.load(file)

algorithms = data["algorithms"]

labels = [
    result["algorithm"].replace("_", " ").title()
    for result in algorithms
]

# Graph 1: Throughput comparison
sequential = [
    result["sequential_throughput_rps"]
    for result in algorithms
]

concurrent = [
    result["concurrent_throughput_rps"]
    for result in algorithms
]

x = range(len(labels))
width = 0.35

plt.figure(figsize=(10, 6))
plt.bar(
    [i - width / 2 for i in x],
    sequential,
    width,
    label="Sequential"
)
plt.bar(
    [i + width / 2 for i in x],
    concurrent,
    width,
    label="Concurrent"
)

plt.xticks(list(x), labels)
plt.title("Throughput Comparison Across Algorithms")
plt.xlabel("Load Balancing Algorithm")
plt.ylabel("Requests per Second")
plt.legend()
plt.tight_layout()
plt.savefig(RESULTS_DIR / "throughput_comparison.png", dpi=300)
plt.close()


# Graph 2: Response latency comparison
average_latency = [
    result["sequential_average_latency_ms"]
    for result in algorithms
]

p95_latency = [
    result["sequential_p95_latency_ms"]
    for result in algorithms
]

plt.figure(figsize=(10, 6))
plt.bar(
    [i - width / 2 for i in x],
    average_latency,
    width,
    label="Average Latency"
)
plt.bar(
    [i + width / 2 for i in x],
    p95_latency,
    width,
    label="P95 Latency"
)

plt.xticks(list(x), labels)
plt.title("Response Latency Comparison Across Algorithms")
plt.xlabel("Load Balancing Algorithm")
plt.ylabel("Latency (Milliseconds)")
plt.legend()
plt.tight_layout()
plt.savefig(RESULTS_DIR / "latency_comparison.png", dpi=300)
plt.close()


# Graph 3: Backend request distribution
server_ids = list(algorithms[0]["per_server_requests"].keys())

plt.figure(figsize=(10, 6))

for result in algorithms:
    distribution = result["per_server_requests"]

    values = [distribution.get(server, 0) for server in server_ids]

    plt.plot(
        server_ids,
        values,
        marker="o",
        label=result["algorithm"].replace("_", " ").title()
    )

plt.title("Backend Request Distribution Across Algorithms")
plt.xlabel("Backend Server")
plt.ylabel("Successful Requests")
plt.legend()
plt.tight_layout()
plt.savefig(RESULTS_DIR / "backend_distribution_comparison.png", dpi=300)
plt.close()


print("Performance comparison graphs generated successfully!")
print("Saved:")
print(" - results/throughput_comparison.png")
print(" - results/latency_comparison.png")
print(" - results/backend_distribution_comparison.png")
