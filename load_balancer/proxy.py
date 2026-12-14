
"""
TCP Reverse Proxy with health-aware load-balancing algorithms.

Supported algorithms:
- round_robin
- weighted_round_robin
- least_connections
"""

import logging
import socket
import threading
from typing import List, Optional

from backend_servers.config import (
    BACKEND_SERVERS,
    ENCODING,
    LINE_TERMINATOR,
    MAX_MSG_BYTES,
    ServerConfig,
)
from load_balancer.connection_manager import ConnectionManager
from load_balancer.algorithms import (
    WeightedRoundRobinSelector,
    LeastConnectionsSelector,
)

PROXY_HOST = "127.0.0.1"
PROXY_PORT = 9000
BACKEND_TIMEOUT = 5.0
CLIENT_TIMEOUT = 30.0
BACKLOG = 64

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("proxy")

_HealthMonitor = None


def _get_health_monitor_class():
    global _HealthMonitor
    if _HealthMonitor is None:
        from load_balancer.health_monitor import HealthMonitor
        _HealthMonitor = HealthMonitor
    return _HealthMonitor


class RoundRobinSelector:
    """Thread-safe, health-aware Round Robin selector."""

    def __init__(self, servers: List[ServerConfig]) -> None:
        if not servers:
            raise ValueError("At least one backend server is required.")
        self._servers = list(servers)
        self._index = 0
        self._lock = threading.Lock()

    def next(
        self, available: Optional[List[ServerConfig]] = None
    ) -> ServerConfig:
        pool = list(available) if available is not None else self._servers
        if not pool:
            raise RuntimeError("No healthy backends available.")

        with self._lock:
            for _ in range(len(self._servers)):
                server = self._servers[self._index]
                self._index = (self._index + 1) % len(self._servers)
                if server in pool:
                    return server

            # Support alternate server lists used by tests.
            server = pool[self._index % len(pool)]
            self._index += 1
            return server

    @property
    def server_count(self) -> int:
        return len(self._servers)


class ProxyServer:
    """Threaded TCP reverse proxy with dynamic backend selection."""

    def __init__(
        self,
        host: str = PROXY_HOST,
        port: int = PROXY_PORT,
        servers: Optional[List[ServerConfig]] = None,
        health_monitor=None,
        algorithm: str = "round_robin",
    ) -> None:
        supported = {
            "round_robin",
            "weighted_round_robin",
            "least_connections",
        }
        if algorithm not in supported:
            raise ValueError(
                f"Unsupported algorithm {algorithm!r}. "
                f"Choose one of: {', '.join(sorted(supported))}"
            )

        self.host = host
        self.port = port
        self.address = f"{host}:{port}"
        self._all_servers = (
            list(servers) if servers is not None else list(BACKEND_SERVERS)
        )
        if not self._all_servers:
            raise ValueError("At least one backend server is required.")

        self.algorithm = algorithm
        self._algorithm_lock = threading.RLock()

        if algorithm == "round_robin":
            self._selector = RoundRobinSelector(self._all_servers)
        elif algorithm == "weighted_round_robin":
            self._selector = WeightedRoundRobinSelector(self._all_servers)
        else:
            self._selector = LeastConnectionsSelector(self._all_servers)

        self._manager = ConnectionManager(
            [server.server_id for server in self._all_servers]
        )
        self._monitor = health_monitor
        self._running = False
        self._server_socket: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None

    @property
    def manager(self) -> ConnectionManager:
        return self._manager

    @property
    def health_monitor(self):
        return self._monitor

    def set_algorithm(self, algorithm: str) -> None:
        """Safely change the active load-balancing algorithm."""
        supported = {
            "round_robin",
            "weighted_round_robin",
            "least_connections",
        }
        if algorithm not in supported:
            raise ValueError(f"Unsupported algorithm: {algorithm}")

        if algorithm == "round_robin":
            selector = RoundRobinSelector(self._all_servers)
        elif algorithm == "weighted_round_robin":
            selector = WeightedRoundRobinSelector(self._all_servers)
        else:
            selector = LeastConnectionsSelector(self._all_servers)

        with self._algorithm_lock:
            self._selector = selector
            self.algorithm = algorithm

        logger.info("Load-balancing algorithm changed to %s", algorithm)

    def start(self) -> None:
        if self._running:
            logger.warning("Proxy already running.")
            return

        self._server_socket = socket.socket(
            socket.AF_INET, socket.SOCK_STREAM
        )
        self._server_socket.setsockopt(
            socket.SOL_SOCKET, socket.SO_REUSEADDR, 1
        )
        self._server_socket.bind((self.host, self.port))
        self._server_socket.listen(BACKLOG)
        self._server_socket.settimeout(1.0)

        self._running = True
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="proxy-accept",
            daemon=True,
        )
        self._accept_thread.start()

        logger.info(
            "Proxy started on %s using %s (%d backends).",
            self.address,
            self.algorithm,
            self._selector.server_count,
        )

    def stop(self) -> None:
        if not self._running:
            return

        self._running = False

        if self._server_socket:
            try:
                self._server_socket.close()
            except OSError:
                pass

        if self._accept_thread:
            self._accept_thread.join(timeout=3.0)

        logger.info(
            "Proxy stopped — %d requests forwarded.",
            self._manager.total_requests,
        )

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    def _healthy_pool(self) -> List[ServerConfig]:
        if self._monitor is None:
            return self._all_servers

        pool = self._monitor.healthy_servers()
        if not pool:
            logger.warning("No healthy backend servers available.")
        return pool

    def _accept_loop(self) -> None:
        while self._running:
            try:
                client_sock, addr = self._server_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            logger.info("Client connected: %s:%d", *addr)
            self._manager.connection_opened()

            thread = threading.Thread(
                target=self._handle_client,
                args=(client_sock, addr),
                name=f"proxy-client-{addr[1]}",
                daemon=True,
            )
            thread.start()

    def _handle_client(
        self, client_sock: socket.socket, addr: tuple
    ) -> None:
        client_sock.settimeout(CLIENT_TIMEOUT)
        buffer = b""
        nl = LINE_TERMINATOR.encode(ENCODING)

        try:
            while self._running:
                try:
                    chunk = client_sock.recv(MAX_MSG_BYTES)
                except (socket.timeout, OSError):
                    break

                if not chunk:
                    break

                buffer += chunk

                while nl in buffer:
                    line, buffer = buffer.split(nl, 1)
                    message = line.decode(
                        ENCODING, errors="replace"
                    ).strip()

                    if not message:
                        continue

                    response = self._forward(message, addr)

                    if response is None:
                        error = (
                            '{"error":"all backends unavailable"}'
                            + LINE_TERMINATOR
                        )
                        try:
                            client_sock.sendall(error.encode(ENCODING))
                        except OSError:
                            return
                        continue

                    try:
                        client_sock.sendall(
                            (response + LINE_TERMINATOR).encode(ENCODING)
                        )
                    except OSError:
                        return

        finally:
            try:
                client_sock.close()
            except OSError:
                pass

            self._manager.connection_closed()
            logger.info(
                "Client %s:%d disconnected.",
                *addr,
            )

    def _forward(
        self, message: str, client_addr: tuple
    ) -> Optional[str]:
        nl = LINE_TERMINATOR.encode(ENCODING)
        pool = self._healthy_pool()

        if not pool:
            return None

        with self._algorithm_lock:
            algorithm = self.algorithm
            selector = self._selector

        try:
            if algorithm == "least_connections":
                backend = selector.next(
                    pool,
                    self._manager.active_requests(),
                )
            else:
                backend = selector.next(pool)
        except RuntimeError:
            return None

        logger.info(
            "Routing [%s:%d] to %s using %s.",
            *client_addr,
            backend.server_id,
            algorithm,
        )

        self._manager.request_started(backend.server_id)

        try:
            with socket.create_connection(
                (backend.host, backend.port),
                timeout=BACKEND_TIMEOUT,
            ) as backend_socket:
                backend_socket.settimeout(BACKEND_TIMEOUT)
                backend_socket.sendall(
                    (message + LINE_TERMINATOR).encode(ENCODING)
                )

                data = b""
                while nl not in data:
                    chunk = backend_socket.recv(MAX_MSG_BYTES)
                    if not chunk:
                        break

                    data += chunk

                    if len(data) > MAX_MSG_BYTES * 4:
                        logger.warning(
                            "Backend %s response exceeds size limit.",
                            backend.server_id,
                        )
                        break

            if not data:
                return None

            response = data.split(nl)[0].decode(
                ENCODING, errors="replace"
            )

            self._manager.record_request(backend.server_id)

            logger.info(
                "Response from %s sent to client.",
                backend.server_id,
            )
            return response

        except (OSError, socket.timeout) as exc:
            logger.error(
                "Backend %s (%s) unreachable: %s",
                backend.server_id,
                backend.address,
                exc,
            )
            return None

        finally:
            self._manager.request_finished(backend.server_id)

    def stats(self) -> dict:
        result = self._manager.snapshot()
        result["proxy_address"] = self.address
        result["backends"] = self._selector.server_count
        result["algorithm"] = self.algorithm

        if self._monitor:
            result["health"] = self._monitor.snapshot()

        return result

    def __repr__(self) -> str:
        result = self.stats()
        return (
            f"ProxyServer({result['proxy_address']!r}, "
            f"algorithm={self.algorithm!r}, "
            f"total={result['total_requests']}, "
            f"active={result['active_conns']})"
        )
