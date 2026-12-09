"""冪等性の純粋な判定（ハッシュ・キー検証・突き合わせ）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from message_api.domain.idempotency import (
    IdemOutcome,
    IdemRecord,
    decide,
    is_expired,
    request_fingerprint,
    validate_idempotency_key,
)

NOW = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)


def record(status: str, **kwargs: object) -> IdemRecord:
    values: dict[str, object] = {
        "operation": "generate",
        "request_hash": "h",
        "received_at": NOW - timedelta(hours=1),
        "status": status,
        "job_id": "job-1",
    }
    values.update(kwargs)
    return IdemRecord(**values)  # type: ignore[arg-type]


def run(rec: IdemRecord | None, deleted: bool = False, op: str = "generate", h: str = "h"):  # noqa: ANN201
    return decide(rec, op, h, NOW, lambda _job_id: deleted)


def test_fingerprint_ignores_order_and_separator_whitespace() -> None:
    a = request_fingerprint("generate", {"a": 1, "b": {"x": "y", "z": [1, 2]}})
    b = request_fingerprint("generate", {"b": {"z": [1, 2], "x": "y"}, "a": 1})
    assert a == b


def test_fingerprint_keeps_whitespace_inside_strings() -> None:
    assert request_fingerprint("generate", {"a": "x y"}) != request_fingerprint(
        "generate", {"a": "x  y"}
    )


def test_fingerprint_differs_by_operation_and_value() -> None:
    base = request_fingerprint("generate", {"a": 1})
    assert base != request_fingerprint("regenerate", {"a": 1})
    assert base != request_fingerprint("generate", {"a": 2})


def test_fingerprint_excludes_idempotency_key() -> None:
    assert request_fingerprint(
        "generate", {"a": 1, "idempotency_key": "k1"}
    ) == request_fingerprint("generate", {"a": 1, "idempotency_key": "k2"})


@pytest.mark.parametrize("key", ["a", "A" * 255, "あ" * 255])
def test_valid_keys(key: str) -> None:
    assert validate_idempotency_key(key) == key


@pytest.mark.parametrize("key", ["", "a" * 256, None, 1])
def test_invalid_keys(key: object) -> None:
    with pytest.raises(ValueError):
        validate_idempotency_key(key)


def test_keys_are_case_sensitive() -> None:
    assert validate_idempotency_key("Key") != validate_idempotency_key("key")


def test_expiry_boundary_is_24_hours() -> None:
    received = NOW - timedelta(hours=24)
    assert is_expired(received, NOW)
    assert not is_expired(received + timedelta(seconds=1), NOW)


def test_decide_no_record_or_expired_proceeds() -> None:
    assert run(None).outcome is IdemOutcome.PROCEED
    old = record("succeeded", received_at=NOW - timedelta(hours=24))
    assert run(old).outcome is IdemOutcome.PROCEED


def test_decide_conflict_on_hash_or_operation() -> None:
    assert run(record("succeeded"), h="other").outcome is IdemOutcome.CONFLICT
    assert run(record("succeeded"), op="proofread").outcome is IdemOutcome.CONFLICT


def test_decide_conflict_takes_priority_over_deleted() -> None:
    assert run(record("succeeded"), deleted=True, h="x").outcome is IdemOutcome.CONFLICT


def test_decide_replay_succeeded() -> None:
    d = run(record("succeeded"))
    assert (d.outcome, d.job_id) == (IdemOutcome.REPLAY_SUCCEEDED, "job-1")


def test_decide_replay_failed_non_retryable() -> None:
    d = run(record("failed", retryable=False, http_status=422, error_code="content_policy"))
    assert d.outcome is IdemOutcome.REPLAY_FAILED
    assert (d.http_status, d.error_code, d.retryable, d.job_id) == (
        422,
        "content_policy",
        False,
        "job-1",
    )


def test_decide_retryable_failed_is_new_attempt() -> None:
    assert run(record("failed", retryable=True)).outcome is IdemOutcome.PROCEED


@pytest.mark.parametrize("status", ["queued", "processing"])
def test_decide_in_progress(status: str) -> None:
    d = run(record(status))
    assert (d.outcome, d.job_id, d.status) == (IdemOutcome.IN_PROGRESS, "job-1", status)


def test_decide_pending_without_job_is_in_progress() -> None:
    assert run(record("pending", job_id=None)).outcome is IdemOutcome.IN_PROGRESS


@pytest.mark.parametrize(
    "rec",
    [record("succeeded"), record("failed", retryable=False), record("queued")],
)
def test_decide_deleted(rec: IdemRecord) -> None:
    assert run(rec, deleted=True).outcome is IdemOutcome.DELETED
