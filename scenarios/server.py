"""The server a benchmark.py --v2 run starts for one config: its own process, in its own directory, on 127.0.0.1.

It runs with a pidfile in a directory the run created, so the run waits for and signals only that process, and
it sends a management command only to a server whose process id is the one in that pidfile.
"""

import errno
import logging
import os
import shutil
import signal
import socket
import tempfile
import time
from pathlib import Path
from typing import Optional

import valkey

from valkey_server import DEFAULT_PORT, DEFAULT_TIMEOUT, ServerLauncher

HOST = "127.0.0.1"
PIDFILE = "valkey-server.pid"


class ServerNotOwned(RuntimeError):
    """The server on the port is not the one this run started, so the config fails without touching it."""


def port_in_use(port: int) -> bool:
    """Whether something listens on the port, on any IPv4 or IPv6 address. A socket in TIME_WAIT does not
    count, since a new server can bind past it."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:  # no IPv6 on this host
            continue
        with sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                sock.bind((address, port))
            except OSError as error:
                if error.errno == errno.EADDRINUSE:
                    return True
    return False


def _alive(pid: int) -> bool:
    """Whether the process is running (a zombie has exited)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


class OwnedServerLauncher(ServerLauncher):
    """ServerLauncher for one --v2 config. The server gets its own directory (``dir``) with its pidfile, which
    are removed with remove(). Each launch starts with no dump.rdb or appendonly files there, refuses a port
    something already listens on, and checks that the server answering on it is the pidfile's process before
    the cluster setup or any other command. shutdown() stops only that process."""

    def __init__(self, results_dir: str, valkey_path: str, cores: Optional[str]):
        super().__init__(results_dir, valkey_path, cores, target_ip=HOST)
        self.server_dir = Path(tempfile.mkdtemp(prefix="valkey-server-"))
        self.pidfile = self.server_dir / PIDFILE
        self.pid: Optional[int] = None
        self.owned = False

    def launch(
        self, cluster_mode, tls_mode, io_threads=None, module_path=None, config=None
    ):
        """Start the server in its own directory with its pidfile, after the checks the class names."""
        config = dict(config or {})
        config["custom-server-configs"] = dict(
            config.get("custom-server-configs") or {},
            dir=str(self.server_dir),
            pidfile=str(self.pidfile),
        )
        self.pid, self.owned = None, False
        self.pidfile.unlink(missing_ok=True)
        # Every server starts empty, so nothing it would load is left in its directory.
        for path in [
            self.server_dir / "dump.rdb",
            *self.server_dir.glob("appendonly*"),
        ]:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        if port_in_use(DEFAULT_PORT):
            raise ServerNotOwned(
                f"port {DEFAULT_PORT} is already in use, so this run does not start its server there"
            )
        super().launch(cluster_mode, tls_mode, io_threads, module_path, config)

    def _build_server_command(self, *args, **kwargs) -> list:
        """ServerLauncher's command, listening on 127.0.0.1 only, since the run connects there and the
        server runs with protected mode off."""
        return super()._build_server_command(*args, **kwargs) + ["--bind", HOST]

    def _wait_for_server_ready(
        self, tls_mode: bool, timeout: int = DEFAULT_TIMEOUT
    ) -> None:
        """Wait for PING, then check the answering server is the pidfile's process."""
        super()._wait_for_server_ready(tls_mode, timeout)
        deadline = time.monotonic() + timeout
        while self.pid is None:
            try:
                self.pid = int(self.pidfile.read_text().strip())
            except (OSError, ValueError):
                if time.monotonic() >= deadline:
                    raise ServerNotOwned(
                        f"the server wrote no pidfile at {self.pidfile}"
                    )
                time.sleep(0.1)
        with self._client_context(tls_mode) as client:
            answering = int(client.info("server")["process_id"])
        if answering != self.pid:
            raise ServerNotOwned(
                f"the server on port {DEFAULT_PORT} is process {answering}, not process {self.pid} "
                "this run started"
            )
        self.owned = True

    def shutdown(self, tls_mode: bool) -> None:
        """Stop the server this launcher started: SHUTDOWN NOSAVE when it was checked as this run's, then
        SIGTERM and SIGKILL to its process alone, waiting for it to exit."""
        pid = self.pid
        if pid is None:
            try:
                pid = int(self.pidfile.read_text().strip())
            except (OSError, ValueError):
                return  # this launcher started no server
        if self.owned:
            try:
                with self._client_context(tls_mode) as client:
                    client.shutdown(nosave=True)
            except Exception as error:
                logging.warning(f"Could not send shutdown command: {error}")
        # A server that was sent SHUTDOWN gets time to exit on its own, any other only SIGTERM and SIGKILL.
        stages = [(None, 30)] if self.owned else []
        for sig, wait in stages + [(signal.SIGTERM, 5), (signal.SIGKILL, 5)]:
            if sig is not None and _alive(pid):
                logging.warning(
                    f"Server process {pid} still running, sending {sig.name}"
                )
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + wait
            while _alive(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if not _alive(pid):
                logging.info(f"Server process {pid} has exited")
                self.pid, self.owned = None, False
                return
        raise RuntimeError(f"Cannot stop valkey-server process {pid}")

    def remove(self) -> None:
        """Remove the server's own directory."""
        shutil.rmtree(self.server_dir, ignore_errors=True)
