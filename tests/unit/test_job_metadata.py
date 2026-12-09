"""job_metadata（Correlation_ID、モデル識別子、テンプレート版、親 Job_ID の記録）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from message_api.domain.enums import ErrorCode, GenerationMode, MessageType
from message_api.domain.errors import build_envelope, build_failed_envelope
from message_api.domain.job_metadata import record_model_usage
from message_api.domain.job_state import (
    create_job,
    mark_failed,
    mark_processing,
    mark_succeeded,
)
from message_api.domain.models import ErrorBody, GenerationJob, JobInput, StyleParameters

T0 = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
T1 = T0 + timedelta(seconds=5)


def _job(correlation_id: str | None = None, parent_job_id: str | None = None) -> GenerationJob:
    return create_job(
        api_client_id="client-1",
        owner_id="owner-1",
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        job_input=JobInput(),
        style_parameters=StyleParameters("t", "w", "l", "e", 0, "ja"),
        now=T0,
        correlation_id=correlation_id,
        parent_job_id=parent_job_id,
    )


def test_correlation_id_recorded_as_received_and_in_envelope() -> None:
    value = " 相関ID-１ \n"
    job = _job(correlation_id=value)
    assert job.correlation_id == value
    assert build_envelope(job).correlation_id == value
    done = mark_succeeded(mark_processing(job, now=T0), now=T1)
    assert build_envelope(done).correlation_id == value
    failed = mark_failed(
        job, now=T1, error=ErrorBody(ErrorCode.TIMEOUT, "時間切れ", retryable=True)
    )
    assert build_failed_envelope(failed, failed.error).correlation_id == value  # type: ignore[arg-type]


def test_correlation_id_omitted_is_none() -> None:
    job = _job()
    assert job.correlation_id is None
    assert build_envelope(job).correlation_id is None


@pytest.mark.parametrize("length", [1, 128])
def test_correlation_id_boundary_ok(length: int) -> None:
    value = "あ" * length
    assert _job(correlation_id=value).correlation_id == value


@pytest.mark.parametrize("value", ["", "a" * 129, "あ" * 129])
def test_correlation_id_out_of_range_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        _job(correlation_id=value)


def test_record_model_usage_records_and_keeps_original() -> None:
    job = mark_processing(_job(), now=T0)
    assert job.model_id is None and job.template_version is None
    recorded = record_model_usage(job, model_id="model-a", template_version="v1", now=T1)
    assert recorded.model_id == "model-a"
    assert recorded.template_version == "v1"
    assert recorded.updated_at == T1
    assert recorded.status is job.status
    assert job.model_id is None and job.template_version is None
    assert job.updated_at == T0


def test_job_without_model_call_keeps_none() -> None:
    job = mark_failed(
        _job(), now=T1, error=ErrorBody(ErrorCode.CONTENT_POLICY_VIOLATION, "違反", False)
    )
    assert job.model_id is None
    assert job.template_version is None


def test_record_model_usage_same_value_is_noop() -> None:
    recorded = record_model_usage(_job(), model_id="m", template_version="v1", now=T0)
    again = record_model_usage(recorded, model_id="m", template_version="v1", now=T1)
    assert again is recorded
    assert again.updated_at == T0


@pytest.mark.parametrize(("model_id", "version"), [("m2", "v1"), ("m", "v2")])
def test_record_model_usage_different_value_rejected(model_id: str, version: str) -> None:
    recorded = record_model_usage(_job(), model_id="m", template_version="v1", now=T0)
    with pytest.raises(ValueError):
        record_model_usage(recorded, model_id=model_id, template_version=version, now=T1)
    assert recorded.model_id == "m"
    assert recorded.template_version == "v1"


@pytest.mark.parametrize(("model_id", "version"), [("", "v1"), ("m", "")])
def test_record_model_usage_empty_rejected(model_id: str, version: str) -> None:
    with pytest.raises(ValueError):
        record_model_usage(_job(), model_id=model_id, template_version=version, now=T0)


def test_model_usage_survives_status_change_and_round_trip() -> None:
    job = record_model_usage(
        mark_processing(_job(correlation_id="c-1", parent_job_id="job_P"), now=T0),
        model_id="m",
        template_version="v1",
        now=T0,
    )
    done = mark_succeeded(job, now=T1)
    assert (done.model_id, done.template_version) == ("m", "v1")
    restored = GenerationJob.from_dict(done.to_dict())
    assert restored == done
    assert restored.model_id == "m"
    assert restored.template_version == "v1"
    assert restored.correlation_id == "c-1"
    assert restored.parent_job_id == "job_P"


def test_parent_job_id_recorded_and_in_envelope() -> None:
    job = _job(parent_job_id="job_ORIGINAL")
    assert job.parent_job_id == "job_ORIGINAL"
    envelope = build_envelope(job)
    assert envelope.parent_job_id == "job_ORIGINAL"
    assert envelope.to_dict()["parent_job_id"] == "job_ORIGINAL"


def test_parent_job_id_none_and_empty() -> None:
    assert build_envelope(_job()).parent_job_id is None
    with pytest.raises(ValueError):
        _job(parent_job_id="")
