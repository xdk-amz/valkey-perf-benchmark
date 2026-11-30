"""ClientRunner after_populate steps: DEBUG SPILL every key, then wait for INFO to show the drain."""

from contextlib import contextmanager

import pytest


class FakePipe:
    def __init__(self, client):
        self.client, self.calls = client, []

    def execute_command(self, *args):
        self.calls.append(args)

    def execute(self, raise_on_error=True):
        self.client.spilled += [a[2] for a in self.calls]
        return [
            RuntimeError("busy") if a[2] in self.client.refuse else "OK"
            for a in self.calls
        ]


class FakeClient:
    def __init__(self, keys, refuse=(), info=()):
        self.keys, self.refuse, self.spilled = keys, set(refuse), []
        self.infos = list(info)

    def scan_iter(self, count=1000):
        return iter(self.keys)

    def pipeline(self, transaction=False):
        return FakePipe(self)

    def info(self, section):
        return self.infos.pop(0) if len(self.infos) > 1 else self.infos[0]


def with_client(runner, client):
    @contextmanager
    def ctx(*a, **k):
        yield client

    runner._client_context = ctx
    return runner


def test_spill_all_sends_every_key_in_batches(minimal_client_runner):
    client = FakeClient([f"k{i}" for i in range(5)], refuse={"k3"})
    r = with_client(minimal_client_runner, client)
    r._run_after_populate([{"spill_all": {"batch": 2}}])
    assert client.spilled == ["k0", "k1", "k2", "k3", "k4"]


def test_spill_all_fails_when_every_key_is_refused(minimal_client_runner):
    client = FakeClient(["a", "b"], refuse={"a", "b"})
    r = with_client(minimal_client_runner, client)
    with pytest.raises(RuntimeError, match="refused every DEBUG SPILL"):
        r._run_after_populate([{"spill_all": {}}])


def test_wait_info_returns_once_the_field_reads_the_value(
    minimal_client_runner, monkeypatch
):
    monkeypatch.setattr("valkey_benchmark.time.sleep", lambda s: None)
    f = "ext_storage_num_items_spilling_to_storage"
    client = FakeClient([], info=[{f: 7}, {f: 3}, {f: 0}])
    r = with_client(minimal_client_runner, client)
    r._run_after_populate(
        [
            {
                "wait_info": {
                    "section": "ext_storage",
                    "field": f,
                    "value": 0,
                    "timeout": 5,
                }
            }
        ]
    )
    assert client.infos == [{f: 0}]


def test_wait_info_times_out_with_the_reading(minimal_client_runner):
    client = FakeClient([], info=[{"x": 4}])
    r = with_client(minimal_client_runner, client)
    with pytest.raises(RuntimeError, match="INFO x is 4, not 0"):
        r._run_after_populate(
            [{"wait_info": {"section": "s", "field": "x", "value": 0, "timeout": 0}}]
        )


def test_unknown_step_is_refused(minimal_client_runner):
    with pytest.raises(ValueError, match="unknown after_populate step"):
        minimal_client_runner._run_after_populate([{"sleep": 1}])
