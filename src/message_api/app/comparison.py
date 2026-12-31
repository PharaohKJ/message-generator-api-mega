"""比較対象の Candidate の選択（要件 11.1、11.2、11.7、11.8）。

重複の判定と再生成のやり直しは generation 側で行う。ここでは比較対象を選ぶだけにする。
"""

from __future__ import annotations

from collections.abc import Sequence

from message_api.app.ports import JobRepository, StoredCandidate
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Scope

# 比較対象の最大件数。同じ Project と Event の直近の Candidate を、GSI2 から読む（要件 11.1）。
MAX_COMPARISON_CANDIDATES = 50


def select_comparison_candidates(
    repo: JobRepository,
    scope: Scope,
    project_id: str,
    *,
    event_id: str | None = None,
    parent_job_ids: Sequence[str] = (),
    limit: int = MAX_COMPARISON_CANDIDATES,
    generation_mode: GenerationMode | None = None,
) -> tuple[StoredCandidate, ...]:
    """比較対象の Candidate を作成日時の新しい順に最大 limit 件選ぶ。

    親 Job の系列（``parent_job_ids`` は親から祖先までのすべての Job_ID）と、同じ Project と
    Event（Event を指定しないときは、Event を指定しない Candidate）の直近の Candidate を、
    重複なしで合わせる。論理削除済み、他の API_Client・Owner・Project のものは含めない。
    proofread では適用しないので空を返す（要件 11.7）。
    """
    if generation_mode == GenerationMode.PROOFREAD or limit < 1:
        return ()
    merged: dict[str, StoredCandidate] = {}
    if parent_job_ids:
        for stored in repo.list_candidates_for_jobs(
            scope, project_id, tuple(parent_job_ids), limit=limit
        ):
            merged.setdefault(stored.candidate.candidate_id, stored)
    for stored in repo.list_comparison_candidates(scope, project_id, event_id, limit=limit):
        merged.setdefault(stored.candidate.candidate_id, stored)
    # 呼び出し元の組に属さないものは、リポジトリの実装にかかわらず取り除く
    owned = [
        s
        for s in merged.values()
        if s.client_id == scope.client_id
        and s.owner_id == scope.owner_id
        and s.project_id == project_id
    ]
    owned.sort(key=lambda s: (s.created_at, s.candidate.candidate_id), reverse=True)
    return tuple(owned[:limit])
