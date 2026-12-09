"""Job_ID による Generation_Job の取得（GET /v1/generation-jobs/{job_id}）。

AWS には依存せず、JobRepository を注入して使う。
状態にかかわらず HTTP 200 で、取得した時点の状態を持つ Result_Envelope を返す（要件 2.6、17.4）。
"""

from __future__ import annotations

from message_api.api.dispatcher import ApiResponse, CallerContext
from message_api.app.ports import JobRepository
from message_api.domain.enums import ErrorCode, JobStatus
from message_api.domain.errors import ApiError, build_envelope, build_error
from message_api.domain.models import ResultEnvelope

# 存在しない・他の API_Client の Job・論理削除済みを区別しないため、メッセージも 1 種類にする。
_NOT_FOUND_MESSAGE = "指定された Generation_Job は見つかりません。"


def build_job_envelope(repo: JobRepository, caller: CallerContext, job_id: str) -> ResultEnvelope:
    """取得した時点の状態を持つ Result_Envelope を組み立てる。

    Job が見つからない場合は、理由を区別せず ``not_found``（HTTP 404）の ApiError を送出する
    （要件 2.7）。``repo.get_job`` は、存在しない・他の API_Client に属する・論理削除済み
    のどの場合も None を返す。

    Candidate を取得するのは succeeded のときだけにする。failed の Job は、
    Sync_Timeout の後に生成が終わって Candidate が保存されていても含めない（要件 16.7）。
    """
    job = repo.get_job(job_id, caller.api_client_id)
    if job is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

    if job.status is JobStatus.SUCCEEDED:
        stored = repo.list_job_candidates(caller.api_client_id, job.owner_id, job.job_id)
        candidates = [item.candidate for item in stored]
        return build_envelope(job, candidates, job.warnings)
    return build_envelope(job)


def get_generation_job(repo: JobRepository, caller: CallerContext, job_id: str) -> ApiResponse:
    """GET /v1/generation-jobs/{job_id} のユースケース。

    Returns:
        HTTP 200 と Result_Envelope の辞書を持つ ApiResponse。

    Raises:
        ApiError: Job が見つからないとき（not_found、HTTP 404）。
    """
    envelope = build_job_envelope(repo, caller, job_id)
    return ApiResponse(status=200, body=envelope.to_dict())
