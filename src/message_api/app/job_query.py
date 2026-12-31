"""Job_ID による Generation_Job の取得（GET /v1/projects/{project_id}/generation-jobs/{job_id}）。

AWS には依存せず、JobRepository と ProjectRepository を注入して使う。
状態にかかわらず HTTP 200 で、取得した時点の状態を持つ Result_Envelope を返す（要件 2.6、17.4）。
"""

from __future__ import annotations

from message_api.api.dispatcher import ApiResponse
from message_api.app.ports import JobRepository, ProjectRepository
from message_api.domain.enums import ErrorCode, JobStatus
from message_api.domain.errors import ApiError, build_envelope, build_error
from message_api.domain.models import ResultEnvelope, Scope

# 存在しない・別の API_Client や Owner や Project の Job・論理削除済み・Project の削除を区別しない
# ため、メッセージも 1 種類にする。
_NOT_FOUND_MESSAGE = "指定された Generation_Job は見つかりません。"


def require_project(projects: ProjectRepository, scope: Scope, project_id: str) -> None:
    """Project が存在しない、または削除済みなら 404 にする（配下は根の確認を経由して届く）。"""
    if projects.get_project(scope, project_id) is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, "指定された Project は見つかりません。"))


def build_job_envelope(
    repo: JobRepository, scope: Scope, project_id: str, job_id: str
) -> ResultEnvelope:
    """取得した時点の状態を持つ Result_Envelope を組み立てる。

    Job が見つからない場合は、理由を区別せず ``not_found``（HTTP 404）の ApiError を送出する
    （要件 2.7）。Candidate を取得するのは succeeded のときだけにする。failed の Job は、
    Sync_Timeout の後に生成が終わって Candidate が保存されていても含めない（要件 16.7）。
    """
    job = repo.get_job(scope, project_id, job_id)
    if job is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))
    if job.status is JobStatus.SUCCEEDED:
        stored = repo.list_job_candidates(scope, project_id, job.job_id, created_at=job.created_at)
        return build_envelope(job, [item.candidate for item in stored], job.warnings)
    return build_envelope(job)


def get_generation_job(
    repo: JobRepository, projects: ProjectRepository, scope: Scope, project_id: str, job_id: str
) -> ApiResponse:
    """GET /v1/projects/{project_id}/generation-jobs/{job_id} のユースケース。

    Raises:
        ApiError: Project または Job が見つからないとき（not_found、HTTP 404）。
    """
    require_project(projects, scope, project_id)
    envelope = build_job_envelope(repo, scope, project_id, job_id)
    return ApiResponse(status=200, body=envelope.to_dict())
