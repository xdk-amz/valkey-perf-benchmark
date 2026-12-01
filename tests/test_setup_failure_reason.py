"""A failed populate or setup command keeps the reason: its stderr in logs.txt and in the run's failure reason."""

import logging
import sys
from unittest.mock import patch

import pytest

from process_metrics import MetricsProcessor
from valkey_benchmark import CommandFailed, stderr_tail

OOM = "Error from server: OOM command not allowed when used memory > 'maxmemory'."
FAILING = [
    sys.executable,
    "-c",
    "import sys; print('progress'); sys.stderr.write(%r); sys.exit(1)"
    % f"warming up\n{OOM}\n",
]


def test_failed_command_error_and_log_carry_its_stderr(minimal_client_runner, caplog):
    with caplog.at_level(logging.INFO):
        with pytest.raises(RuntimeError) as e:
            minimal_client_runner._run(FAILING, capture_output=True)
    assert str(e.value).endswith(f": warming up | {OOM}")
    assert OOM in caplog.text


def test_stderr_tail_keeps_the_last_lines():
    assert stderr_tail("a\n\nb\nc\nd\n") == ": b | c | d"
    assert stderr_tail("") == stderr_tail(None) == ""


def test_populate_shortfall_names_the_last_failure(minimal_client_runner, monkeypatch):
    monkeypatch.setattr("valkey_benchmark.time.sleep", lambda s: None)
    r = minimal_client_runner
    calls = []

    def run(command, **kw):
        calls.append(kw)
        raise CommandFailed(f"Command failed: /some/path/vb: {OOM}", f"{OOM}\n")

    with (
        patch.object(r, "_build_benchmark_command", return_value=["vb"]),
        patch.object(r, "_run", side_effect=run),
        patch.object(r, "_count_loaded_keys", return_value=1556296),
    ):
        with pytest.raises(RuntimeError) as e:
            r._populate_keyspace(
                "test",
                "SET",
                4000000,
                4000000,
                512,
                1,
                50,
                1,
                retries=2,
                scenario_id="zipfttl",
            )
    assert str(e.value).endswith(f"after 3 attempts, last attempt: {OOM}")
    assert "/some/path" not in str(e.value)
    # every attempt captures stderr, so it reaches the error
    assert all(kw.get("capture_output") for kw in calls) and len(calls) == 3


def test_failed_setup_command_is_the_scenarios_failure_reason(minimal_client_runner):
    r = minimal_client_runner
    scenario = {"id": "s1", "command": "GET k", "setup_commands": ["EVAL 'boom' 0"]}
    with patch.object(
        r, "_client_context", side_effect=RuntimeError("ERR Error compiling script")
    ):
        row = r._run_single_scenario(
            scenario,
            group_id=1,
            profiler=None,
            metrics_processor=MetricsProcessor("abc123", False, False, "<TS>"),
            config_set={},
            config_suffix="default",
        )
    assert row["status"] == "failed"
    assert (
        row["error"]
        == "Setup command \"EVAL 'boom' 0\" failed: ERR Error compiling script"
    )
