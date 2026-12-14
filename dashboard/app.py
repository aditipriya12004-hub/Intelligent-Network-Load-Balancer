"""
Flask dashboard API for the Intelligent Network Load Balancer.
Provides live metrics, algorithm selection, and real traffic simulation.
"""

import json
import socket

from flask import Flask, jsonify, render_template, request

from backend_servers.config import (
    BACKEND_SERVERS,
    ENCODING,
    LINE_TERMINATOR,
)


def create_app(proxy):
    """Create the dashboard application using the running proxy."""

    app = Flask(__name__)

    def send_proxy_request(message):
        """Send one real request through the TCP load-balancer proxy."""

        if not isinstance(message, str) or not message.strip():
            raise ValueError("Request message cannot be empty.")

        if len(message.encode(ENCODING)) > 4096:
            raise ValueError("Request message is too long (maximum 4096 bytes).")

        terminator = LINE_TERMINATOR.encode(ENCODING)
        data = b""

        with socket.create_connection(
            (proxy.host, proxy.port), timeout=8
        ) as client:
            client.settimeout(8)
            client.sendall(
                (message.strip() + LINE_TERMINATOR).encode(ENCODING)
            )

            while terminator not in data:
                chunk = client.recv(4096)
                if not chunk:
                    break
                data += chunk

                if len(data) > 1024 * 1024:
                    raise RuntimeError("Proxy response exceeded size limit.")

        if not data:
            raise RuntimeError("The proxy returned no response.")

        response_line = data.split(terminator, 1)[0]
        return json.loads(response_line.decode(ENCODING))

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/api/status")
    def api_status():
        """Return live proxy metrics and backend health information."""

        stats = proxy.stats()
        health_data = stats.get("health", {})
        request_counts = stats.get("per_server_reqs", {})
        active_requests = stats.get("active_requests", {})

        servers = []

        for server in BACKEND_SERVERS:
            health = health_data.get(server.server_id, {})

            servers.append({
                "server_id": server.server_id,
                "host": server.host,
                "port": server.port,
                "address": f"{server.host}:{server.port}",
                "weight": server.weight,
                "state": health.get("state", "UNKNOWN"),
                "total_checks": health.get("total_checks", 0),
                "total_failures": health.get("total_failures", 0),
                "consecutive_failures": health.get(
                    "consecutive_failures", 0
                ),
                "requests": request_counts.get(server.server_id, 0),
                "active_requests": active_requests.get(
                    server.server_id, 0
                ),
            })

        return jsonify({
            "algorithm": stats.get("algorithm", "unknown"),
            "proxy_address": stats.get("proxy_address", "unknown"),
            "total_requests": stats.get("total_requests", 0),
            "active_connections": stats.get("active_conns", 0),
            "uptime_seconds": stats.get("uptime_seconds", 0),
            "servers": servers,
        })

    @app.route("/api/health")
    def api_health():
        """Return backend health information."""
        stats = proxy.stats()
        return jsonify(stats.get("health", {}))

    @app.route("/api/algorithms", methods=["GET"])
    def api_algorithms():
        return jsonify({
            "algorithms": [
                {"id": "round_robin", "name": "Round Robin"},
                {
                    "id": "weighted_round_robin",
                    "name": "Weighted Round Robin",
                },
                {
                    "id": "least_connections",
                    "name": "Least Connections",
                },
            ],
            "active": proxy.algorithm,
        })

    @app.route("/api/algorithm", methods=["POST"])
    def api_set_algorithm():
        body = request.get_json(silent=True) or {}
        algorithm = body.get("algorithm")

        try:
            proxy.set_algorithm(algorithm)
        except (ValueError, TypeError) as exc:
            return jsonify({"error": str(exc)}), 400

        return jsonify({
            "success": True,
            "algorithm": proxy.algorithm,
            "message": "Algorithm changed successfully.",
        })

    @app.route("/api/request", methods=["POST"])
    def api_single_request():
        body = request.get_json(silent=True) or {}
        message = body.get("message", "Dashboard test request")

        try:
            result = send_proxy_request(message)
            return jsonify({"success": True, "response": result})
        except (ValueError, TypeError) as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            return jsonify({"success": False, "error": str(exc)}), 502

    @app.route("/api/simulate", methods=["POST"])
    def api_simulate():
        body = request.get_json(silent=True) or {}
        count = body.get("count", 10)

        if isinstance(count, bool) or not isinstance(count, int):
            return jsonify({"error": "Count must be an integer."}), 400

        if not 1 <= count <= 100:
            return jsonify({
                "error": "Count must be between 1 and 100."
            }), 400

        results = []

        for number in range(1, count + 1):
            message = f"Dashboard simulation request #{number}"

            try:
                response = send_proxy_request(message)
                results.append({
                    "success": True,
                    "request": number,
                    "response": response,
                })
            except Exception as exc:
                results.append({
                    "success": False,
                    "request": number,
                    "error": str(exc),
                })

        succeeded = sum(1 for item in results if item["success"])

        return jsonify({
            "success": succeeded == count,
            "requested": count,
            "succeeded": succeeded,
            "failed": count - succeeded,
            "results": results,
        })

    return app
