"""Tests for ServerLauncher shutdown logic.

Unit tests for helpers + a real-process test that validates SIGKILL escalation
by spawning a process that ignores SIGTERM (simulating a stuck valkey-server).
The launcher only waits for and signals the PIDs in its own pid files, so the
real-process tests also check that another valkey-server is left alone.
"""

import os
import signal
import subprocess
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

from valkey_server import ServerLauncher


@pytest.fixture
def launcher(tmp_path):
    """Create a minimal ServerLauncher instance with its own results dir."""
    sl = ServerLauncher(
        results_dir=str(tmp_path),
        valkey_path="/tmp/valkey",
    )
    sl.config = None
    return sl


def _own(launcher, pid: int, port: int = 6379) -> None:
    """Record ``pid`` as the server the launcher started on ``port``."""
    launcher.started_ports.add(port)
    launcher._pidfile(port).write_text(f"{pid}\n")


# ---------------------------------------------------------------------------
# Unit tests for simple helpers (no time mocking needed)
# ---------------------------------------------------------------------------


class TestValkeyProcessesRunning:
    """Test _valkey_processes_running helper."""

    @patch("valkey_server._is_running_server", return_value=True)
    def test_returns_true_when_own_server_running(self, _alive, launcher):
        _own(launcher, 12345)
        assert launcher._valkey_processes_running() is True

    @patch("valkey_server._is_running_server", return_value=False)
    def test_returns_false_when_own_server_exited(self, _alive, launcher):
        _own(launcher, 12345)
        assert launcher._valkey_processes_running() is False

    def test_returns_false_when_nothing_started(self, launcher):
        assert launcher._valkey_processes_running() is False


class TestGetValkeyPids:
    """Test _get_valkey_pids helper."""

    @patch("valkey_server._is_running_server", return_value=True)
    def test_returns_pids_from_own_pid_files(self, _alive, launcher):
        _own(launcher, 12345, port=7000)
        _own(launcher, 67890, port=7001)
        assert launcher._get_valkey_pids() == ["12345", "67890"]

    @patch("valkey_server._is_running_server", return_value=True)
    def test_ignores_missing_or_bad_pid_files(self, _alive, launcher):
        launcher.started_ports.update({7000, 7001})
        launcher._pidfile(7001).write_text("not a pid\n")
        assert launcher._get_valkey_pids() == []

    def test_returns_empty_when_nothing_started(self, launcher):
        assert launcher._get_valkey_pids() == []


class TestWaitForPortAvailable:
    """Test _wait_for_port_available helper."""

    @patch("valkey_server.subprocess.run")
    def test_returns_immediately_when_port_free(self, mock_run, launcher):
        """Port is free (no output lines) — should return quickly."""
        mock_run.return_value = MagicMock(
            returncode=0, stdout="State  Recv-Q Send-Q Local Address:Port\n"
        )
        start = time.time()
        launcher._wait_for_port_available(port=6379, timeout=10)
        elapsed = time.time() - start
        assert (
            elapsed < 2.0
        ), f"Should return immediately when port free, took {elapsed:.1f}s"

    @patch("valkey_server.subprocess.run")
    def test_waits_until_port_free(self, mock_run, launcher):
        """Port is busy first, then becomes free after 2 calls."""
        busy_result = MagicMock(
            returncode=0,
            stdout="State  Recv-Q Send-Q Local Address:Port\nLISTEN 0      511    *:6379\n",
        )
        free_result = MagicMock(
            returncode=0, stdout="State  Recv-Q Send-Q Local Address:Port\n"
        )
        mock_run.side_effect = [busy_result, busy_result, free_result]

        start = time.time()
        launcher._wait_for_port_available(port=6379, timeout=10)
        elapsed = time.time() - start
        # Should take ~2s (2 sleep(1) iterations before free)
        assert 1.5 < elapsed < 4.0, f"Expected ~2s wait, got {elapsed:.1f}s"

    @patch("valkey_server.subprocess.run")
    def test_proceeds_after_timeout(self, mock_run, launcher):
        """Port never frees — should warn and proceed after timeout."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="State  Recv-Q Send-Q Local Address:Port\nLISTEN 0      511    *:6379\n",
        )
        start = time.time()
        # Use short timeout so test doesn't take long
        launcher._wait_for_port_available(port=6379, timeout=3)
        elapsed = time.time() - start
        assert 2.5 < elapsed < 5.0, f"Should wait ~3s then proceed, took {elapsed:.1f}s"

    @patch("valkey_server.subprocess.run")
    def test_handles_ss_failure(self, mock_run, launcher):
        """If ss command fails, should still proceed after timeout."""
        mock_run.side_effect = Exception("ss not found")
        start = time.time()
        launcher._wait_for_port_available(port=6379, timeout=3)
        elapsed = time.time() - start
        assert 2.5 < elapsed < 5.0, f"Should wait ~3s then proceed, took {elapsed:.1f}s"


# ---------------------------------------------------------------------------
# Real-process test: validates shutdown + SIGKILL escalation
# ---------------------------------------------------------------------------

# Python script that ignores SIGTERM and keeps running.
# Contains "src/valkey-server" in its command line, like a real server.
_STUBBORN_SCRIPT = """
import signal
import time
import sys

# Ignore SIGTERM completely (simulates stuck valkey-server)
signal.signal(signal.SIGTERM, signal.SIG_IGN)

# Stay alive until killed with SIGKILL
while True:
    time.sleep(0.1)
"""


@pytest.mark.slow
class TestShutdownWithRealProcess:
    """Spawn real processes that ignore SIGTERM, verify SIGKILL escalation.

    Marked slow. The launcher signals only the PID in its own pid file, so the
    test cannot touch servers it did not start.
    """

    @pytest.fixture
    def spawn_stubborn(self, tmp_path):
        """Return a function that spawns a SIGTERM-resistant fake server."""
        script_dir = tmp_path / "fake" / "src"
        script_dir.mkdir(parents=True)
        script_path = script_dir / "valkey-server"
        script_path.write_text(_STUBBORN_SCRIPT)
        procs = []

        def spawn():
            proc = subprocess.Popen(
                [sys.executable, str(script_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(proc)
            # Give it a moment to set up signal handler
            time.sleep(0.3)
            return proc

        yield spawn
        # Cleanup: ensure every spawned process is dead no matter what
        for proc in procs:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass

    def test_sigkill_escalation_kills_stubborn_process(self, launcher, spawn_stubborn):
        """_wait_for_process_shutdown should SIGKILL a SIGTERM-resistant process."""
        stubborn = spawn_stubborn()
        assert stubborn.poll() is None, "Stubborn process should be alive"
        _own(launcher, stubborn.pid)

        with patch.object(launcher, "_wait_for_port_available"):
            # Use a short timeout (2s) so test doesn't take 30s
            launcher._wait_for_process_shutdown(timeout=2)

        # Reap the child process (it's a zombie until parent calls wait)
        # and verify it was killed by a signal
        exit_code = stubborn.wait(timeout=10)
        # Negative exit code means killed by signal; -9 = SIGKILL
        assert (
            exit_code == -signal.SIGKILL
        ), f"Process should have been killed by SIGKILL (exit -9), got: {exit_code}"

    def test_other_servers_are_left_alone(self, launcher, spawn_stubborn):
        """A server the launcher did not start is never signalled."""
        other = spawn_stubborn()
        start = time.time()
        launcher._wait_for_process_shutdown(timeout=2)
        assert time.time() - start < 2.0, "nothing of ours runs, so no wait"
        assert other.poll() is None, "the other server must still be running"

    def test_graceful_shutdown_no_sigkill_needed(self, launcher):
        """When no process is running, _wait_for_process_shutdown returns quickly."""
        start = time.time()
        launcher._wait_for_process_shutdown(timeout=30)
        elapsed = time.time() - start
        # Should return almost immediately (< 2s) since no process exists
        assert elapsed < 2.0, f"Should return fast when no process, took {elapsed:.1f}s"


class TestLaunchUsesOwnPortAndPidFile:
    """A single node starts on the configured port and writes a pid file."""

    def test_launch_server_uses_config_port_and_pid_file(self, launcher):
        launcher.config = {"port": 47123}
        with (
            patch.object(launcher, "_run") as run,
            patch.object(launcher, "_wait_for_server_ready"),
        ):
            launcher._launch_server(tls_mode=False, cluster_mode=False)
        cmd = run.call_args[0][0]
        assert cmd[cmd.index("--port") + 1] == "47123"
        assert cmd[cmd.index("--pidfile") + 1] == str(launcher._pidfile(47123))
        assert launcher.started_ports == {47123}

    def test_management_client_uses_config_port(self, launcher):
        launcher.config = {"port": 47123}
        client = launcher._create_client(tls_mode=False)
        try:
            assert client.connection_pool.connection_kwargs["port"] == 47123
        finally:
            client.close()
