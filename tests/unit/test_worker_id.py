"""Unit tests for worker identity generation."""

from curio import worker


def test_build_worker_id_is_unique_across_calls_with_same_host_and_pid(monkeypatch) -> None:
    monkeypatch.setattr(worker.socket, "gethostname", lambda: "worker-host")
    monkeypatch.setattr(worker.os, "getpid", lambda: 4242)

    ids = {worker._build_worker_id() for _ in range(50)}

    assert len(ids) == 50
    assert all(worker_id.startswith("worker-host:4242:") for worker_id in ids)
