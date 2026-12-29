"""The server benchmark.py --v2 starts for a config: its own directory and pidfile, and only its own process."""

import signal
import socket
from unittest.mock import MagicMock

import pytest

from scenarios import server
from valkey_server import ServerLauncher


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    """An OwnedServerLauncher whose base launch and PING wait are recorded, with port 6379 free."""
    made = server.OwnedServerLauncher(str(tmp_path), str(tmp_path), None)
    launches = []
    monkeypatch.setattr(
        ServerLauncher, "launch", lambda self, *a: launches.append((self, a))
    )
    monkeypatch.setattr(ServerLauncher, "_wait_for_server_ready", lambda self, *a: None)
    monkeypatch.setattr(server, "port_in_use", lambda port: False)
    made.launches = launches
    yield made
    made.remove()


def test_port_in_use_sees_a_listener():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert server.port_in_use(port)
    assert not server.port_in_use(port)


def test_an_occupied_port_fails_before_launch(launcher, monkeypatch):
    monkeypatch.setattr(server, "port_in_use", lambda port: port == 6379)
    with pytest.raises(server.ServerNotOwned, match="port 6379 is already in use"):
        launcher.launch(cluster_mode=False, tls_mode=False)
    assert not launcher.launches


def test_each_launch_runs_in_its_own_directory_with_no_saved_data(launcher, tmp_path):
    d = launcher.server_dir
    for name in ("dump.rdb", "appendonly.aof", "keep.txt"):
        (d / name).write_text("x")
    (d / "appendonlydir").mkdir()
    (d / "appendonlydir" / "base.rdb").write_text("x")
    (tmp_path / "dump.rdb").write_text("not the run's")
    launcher.launch(
        cluster_mode=True, tls_mode=False, config={"custom-server-configs": {"a": 1}}
    )
    assert sorted(p.name for p in d.iterdir()) == ["keep.txt"]
    assert (tmp_path / "dump.rdb").exists()
    ((_, (_, _, _, _, config)),) = launcher.launches
    assert config["custom-server-configs"] == {
        "a": 1,
        "dir": str(d),
        "pidfile": str(d / server.PIDFILE),
    }


def _answering(launcher, monkeypatch, pid):
    client = MagicMock()
    client.info.return_value = {"process_id": pid}
    context = MagicMock()
    context.return_value.__enter__.return_value = client
    monkeypatch.setattr(launcher, "_client_context", context)
    return client


def test_the_answering_server_must_be_the_pidfiles_process(launcher, monkeypatch):
    launcher.pidfile.write_text("111\n")
    _answering(launcher, monkeypatch, 222)
    with pytest.raises(server.ServerNotOwned, match="process 222, not process 111"):
        launcher._wait_for_server_ready(False)
    assert not launcher.owned
    launcher.pid = None
    _answering(launcher, monkeypatch, 111)
    launcher._wait_for_server_ready(False)
    assert launcher.owned and launcher.pid == 111


@pytest.mark.parametrize("owned", [True, False])
def test_shutdown_stops_only_the_pidfiles_process(launcher, monkeypatch, owned):
    launcher.pid, launcher.owned = 111, owned
    client = _answering(launcher, monkeypatch, 111)
    alive, killed = {111: True}, []
    monkeypatch.setattr(server, "_alive", lambda pid: alive.get(pid, False))

    def kill(pid, sig):
        killed.append((pid, sig))
        alive[pid] = False

    monkeypatch.setattr(server.os, "kill", kill)
    # SHUTDOWN does not stop it, so it gets SIGTERM, and nothing looks for other servers.
    monkeypatch.setattr(server.time, "monotonic", iter(range(0, 10**6, 100)).__next__)
    monkeypatch.setattr(
        "subprocess.run", MagicMock(side_effect=AssertionError("pgrep or pkill"))
    )
    launcher.shutdown(False)
    assert killed == [(111, signal.SIGTERM)]
    assert client.shutdown.called is owned
    assert launcher.pid is None and not launcher.owned


def test_the_server_listens_on_127_0_0_1_only(tmp_path):
    args = dict(
        port=6379,
        bind_ip=None,
        cpu_range=None,
        tls_mode=False,
        cluster_mode=False,
        io_threads=None,
        module_path=None,
        log_file="log",
    )
    owned = server.OwnedServerLauncher(str(tmp_path), str(tmp_path), None)
    try:
        cmd = owned._build_server_command(**args)
    finally:
        owned.remove()
    assert cmd[cmd.index("--bind") + 1] == "127.0.0.1"
    assert cmd.count("--bind") == 1
    # main's launcher builds the command it always did.
    plain = ServerLauncher(str(tmp_path), str(tmp_path), None)
    assert "--bind" not in plain._build_server_command(**args)
