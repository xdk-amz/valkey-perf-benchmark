"""ClientRunner after_populate and after_run steps: spill every key, wait for INFO, count key states."""

from contextlib import contextmanager

import pytest


class FakePipe:
    def __init__(self, client):
        self.client, self.calls = client, []

    def execute_command(self, *args):
        self.calls.append(args)

    def execute(self, raise_on_error=True):
        return [self.client.answer(a) for a in self.calls]


class FakeClient:
    def __init__(self, keys, refuse=(), info=(), reply=None):
        self.keys, self.refuse, self.reply = keys, set(refuse), reply
        self.sent, self.infos = [], list(info)

    def scan_iter(self, count=1000):
        return iter(self.keys)

    def pipeline(self, transaction=False):
        return FakePipe(self)

    def answer(self, args):
        self.sent.append(args)
        if self.reply:
            return self.reply(args)
        return RuntimeError("busy") if args[-1] in self.refuse else "OK"

    def info(self, section):
        return self.infos.pop(0) if len(self.infos) > 1 else self.infos[0]


def with_client(runner, client):
    @contextmanager
    def ctx(*a, **k):
        yield client

    runner._client_context = ctx
    return runner


def test_spill_all_sends_the_configured_command_for_every_key(minimal_client_runner):
    client = FakeClient([f"k{i}" for i in range(5)], refuse={"k3"})
    r = with_client(minimal_client_runner, client)
    step = {"spill_all": {"command": "DEBUG EXT-STORAGE SPILL", "batch": 2}}
    r._run_steps([step], "after_populate")
    assert client.sent == [("DEBUG", "EXT-STORAGE", "SPILL", f"k{i}") for i in range(5)]


def test_spill_all_fails_when_every_key_is_refused(minimal_client_runner):
    client = FakeClient(["a", "b"], refuse={"a", "b"})
    r = with_client(minimal_client_runner, client)
    with pytest.raises(RuntimeError, match="refused every DEBUG SPILL"):
        r._run_steps([{"spill_all": {}}], "after_populate")


def test_wait_info_returns_once_the_field_reads_the_value(
    minimal_client_runner, monkeypatch
):
    monkeypatch.setattr("valkey_benchmark.time.sleep", lambda s: None)
    f = "ext_storage_num_items_spilling_to_storage"
    client = FakeClient([], info=[{f: 7}, {f: 3}, {f: 0}])
    r = with_client(minimal_client_runner, client)
    step = {
        "wait_info": {"section": "ext_storage", "field": f, "value": 0, "timeout": 5}
    }
    assert r._run_steps([step], "after_populate") == {}
    assert client.infos == [{f: 0}]


def test_wait_info_times_out_with_the_reading(minimal_client_runner):
    client = FakeClient([], info=[{"x": 4}])
    r = with_client(minimal_client_runner, client)
    step = {"wait_info": {"section": "s", "field": "x", "value": 0, "timeout": 0}}
    with pytest.raises(RuntimeError, match="INFO x is 4, not 0"):
        r._run_steps([step], "after_run")


def test_unknown_step_is_refused(minimal_client_runner):
    with pytest.raises(ValueError, match="unknown after_run step"):
        minimal_client_runner._run_steps([{"sleep": 1}], "after_run")


def test_key_states_measures_the_share_of_values_in_memory(minimal_client_runner):
    states = {"a": 0, "b": 2, "c": 2, "d": 1, "e": 2}
    client = FakeClient(
        list(states),
        reply=lambda a: f"Value at:0x1 refcount:1 encoding:raw storage_state:{states[a[2]]}".encode(),
    )
    r = with_client(minimal_client_runner, client)
    step = {
        "key_states": {
            "command": "DEBUG OBJECT",
            "args": ["fast"],
            "field": "storage_state",
            "in_memory": [0, 1],
            "as": "mem_values_pct",
            "sample": 1,
        }
    }
    assert r._run_steps([step], "after_run") == {
        "mem_values_pct": 40.0,
        "mem_values_pct_keys": 5,
    }
    assert client.sent[0] == ("DEBUG", "OBJECT", "a", "fast")


def test_key_states_fails_on_an_error_reply(minimal_client_runner):
    client = FakeClient(
        ["a"], reply=lambda a: RuntimeError("ERR DEBUG command not allowed")
    )
    r = with_client(minimal_client_runner, client)
    step = {"key_states": {"field": "storage_state", "in_memory": [0], "sample": 1}}
    with pytest.raises(RuntimeError, match="not allowed"):
        r._run_steps([step], "after_run")


def test_key_states_reads_a_parsed_reply(minimal_client_runner):
    client = FakeClient(
        ["a", "b"], reply=lambda a: {"storage_state": 2 if a[2] == "a" else 0}
    )
    r = with_client(minimal_client_runner, client)
    step = {
        "key_states": {
            "field": "storage_state",
            "in_memory": [0, 1],
            "as": "m",
            "sample": 1,
        }
    }
    assert r._run_steps([step], "after_run")["m"] == 50.0


def test_key_states_sample_reads_a_seeded_share_and_gives_an_interval(
    minimal_client_runner,
):
    keys = [f"key:{i:012d}" for i in range(20000)]
    states = {k: (0 if i % 5 == 0 else 2) for i, k in enumerate(keys)}  # 20% in memory
    client = FakeClient(keys, reply=lambda a: {"storage_state": states[a[2]]})
    r = with_client(minimal_client_runner, client)
    step = {
        "key_states": {
            "field": "storage_state",
            "in_memory": [0, 1],
            "as": "m",
            "sample": 0.05,
            "seed": 7,
        }
    }
    got = r._run_steps([step], "after_run")
    assert 0.04 * 20000 < got["m_keys"] < 0.06 * 20000
    assert got["m_lo"] <= got["m"] <= got["m_hi"] and got["m_lo"] < 20 < got["m_hi"]
    first = [a[2] for a in client.sent]
    client.sent.clear()
    r._run_steps([step], "after_run")
    assert [a[2] for a in client.sent] == first  # one seed, one sample


def test_wilson_interval():
    from valkey_benchmark import wilson

    lo, hi = wilson(200, 1000)
    assert round(lo, 4) == 0.1764 and round(hi, 4) == 0.2259
