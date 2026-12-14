"""
backend_servers/config.py
Configuration for the three backend TCP servers.
"""

from dataclasses import dataclass, field
from typing import List

# ── Protocol constants ────────────────────────────────────────────────────────
HOST            = "127.0.0.1"   # All servers bind to localhost
MAX_MSG_BYTES   = 4096          # Maximum inbound message size (bytes)
RECV_TIMEOUT    = 30.0          # Per-connection idle timeout (seconds)
BACKLOG         = 64            # TCP listen() backlog
ENCODING        = "utf-8"       # Message encoding
LINE_TERMINATOR = "\n"          # Protocol line terminator


# ── Server descriptor ─────────────────────────────────────────────────────────
@dataclass
class ServerConfig:
    """Immutable descriptor for one backend server instance."""
    server_id: str
    host:      str
    port:      int
    weight:    int              # Used by weighted algorithms in the load balancer
    # Derived convenience
    address:   str = field(init=False)

    def __post_init__(self) -> None:
        self.address = f"{self.host}:{self.port}"

    def __repr__(self) -> str:
        return (
            f"ServerConfig(id={self.server_id!r}, "
            f"address={self.address!r}, weight={self.weight})"
        )


# ── Three registered backend servers ─────────────────────────────────────────
BACKEND_SERVERS: List[ServerConfig] = [
    ServerConfig(server_id="server-1", host=HOST, port=8001, weight=3),
    ServerConfig(server_id="server-2", host=HOST, port=8002, weight=2),
    ServerConfig(server_id="server-3", host=HOST, port=8003, weight=1),
]

# Lookup helpers
_SERVER_MAP = {cfg.server_id: cfg for cfg in BACKEND_SERVERS}


def get_server_config(server_id: str) -> ServerConfig:
    """Return the ServerConfig for *server_id*, or raise KeyError."""
    try:
        return _SERVER_MAP[server_id]
    except KeyError:
        raise KeyError(
            f"Unknown server_id {server_id!r}. "
            f"Valid ids: {list(_SERVER_MAP)}"
        )


def get_all_configs() -> List[ServerConfig]:
    """Return a copy of the full server list."""
    return list(BACKEND_SERVERS)
