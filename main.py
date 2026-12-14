
"""
main.py
Entry point for the Intelligent Network Load Balancer.

Usage:
    python main.py
    python main.py --algorithm round_robin
    python main.py --algorithm weighted_round_robin
    python main.py --algorithm least_connections
"""
import argparse
import logging
import signal
import sys
import time
import threading

from dashboard.app import create_app

from load_balancer.health_monitor import HealthMonitor
from load_balancer.proxy import ProxyServer
from backend_servers.config import BACKEND_SERVERS


# Logging configuration
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)

logger = logging.getLogger("main")


def main() -> None:

    # Select load-balancing algorithm
    parser = argparse.ArgumentParser(
        description="Intelligent Network Load Balancer"
    )

    parser.add_argument(
        "--algorithm",
        choices=[
            "round_robin",
            "weighted_round_robin",
            "least_connections",
        ],
        default="round_robin",
        help="Load-balancing algorithm",
    )

    args = parser.parse_args()

    # Health monitor callback
    def on_state_change(server_id, old_state, new_state):
        arrow = (
            "⬇" if new_state.value == "DOWN"
            else ("⬆" if new_state.value == "HEALTHY" else "↑")
        )

        print(
            f"\n  {arrow} [{server_id}] "
            f"{old_state.value} → {new_state.value}\n",
            flush=True,
        )

    # Start health monitor
    monitor = HealthMonitor(
        servers=list(BACKEND_SERVERS),
        interval=5.0,
        down_interval=3.0,
        probe_timeout=2.0,
        fail_threshold=2,
        recover_threshold=2,
        on_state_change=on_state_change,
    )

    monitor.start()

    # Start proxy with selected algorithm
    proxy = ProxyServer(
        health_monitor=monitor,
        algorithm=args.algorithm,
    )

    proxy.start()

    # Start Flask dashboard in a background thread
    dashboard_app = create_app(proxy)

    dashboard_thread = threading.Thread(
        target=lambda: dashboard_app.run(
            host="127.0.0.1",
            port=5000,
            debug=False,
            use_reloader=False,
        ),
        name="dashboard",
        daemon=True,
    )

    dashboard_thread.start()

    logger.info("Dashboard available at http://127.0.0.1:5000")


    # Graceful shutdown
    def _shutdown(signum, frame):
        print()

        logger.info("Shutdown signal received — stopping ...")

        proxy.stop()
        monitor.stop()

        stats = proxy.stats()

        print("\n========== FINAL STATISTICS ==========")
        print(f"Algorithm: {args.algorithm}")
        print(f"Total requests: {stats['total_requests']}")
        print(f"Active connections: {stats['active_conns']}")
        print(f"Uptime: {stats['uptime_seconds']} seconds")

        print("\nPer-server request counts:")

        for server_id, count in stats["per_server_reqs"].items():
            print(f"{server_id}: {count}")

        if "health" in stats:
            print("\nBackend health states:")

            for server_id, health in stats["health"].items():
                print(
                    f"{server_id}: {health['state']} "
                    f"(checks={health['total_checks']}, "
                    f"failures={health['total_failures']})"
                )

        print("======================================\n")

        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # Startup information
    print("\n")
    print("==============================================")
    print("   INTELLIGENT NETWORK LOAD BALANCER v0.4")
    print("==============================================")
    print("Proxy: 127.0.0.1:9000")
    print(f"Algorithm: {args.algorithm}")
    print("Health monitoring: Enabled")
    print("Health check interval: 5 seconds")
    print("----------------------------------------------")
    print("Backend servers:")

    for server in BACKEND_SERVERS:
        print(
            f"{server.server_id} | "
            f"{server.host}:{server.port} | "
            f"Weight: {server.weight}"
        )

    print("----------------------------------------------")
    print("Press Ctrl+C to stop")
    print("==============================================\n")

    try:
        while True:
            time.sleep(1)

    except KeyboardInterrupt:
        _shutdown(None, None)


if __name__ == "__main__":
    main()
