"""比較対象の Candidate の選択（要件 11.1、11.2、11.7、11.8）。

重複の判定と再生成のやり直しは generation 側で行う。ここでは比較対象を選ぶだけにする。
"""

from __future__ import annotations

from collections.abc import Sequence

from message_api.app.ports import JobRepository, StoredCandidate
from message_api.domain.enums import GenerationMode

# 比較対象の最大件数（要件 11.1）
MAX_COMPARISON_CANDIDATES = 20


def select_comparison_candidates(
    repo: JobRepository,
    *,
    client_id: str,
    owner_id: str,
    parent_job_ids: Sequence[str] = (),
    event_ref: str | None = None,
    limit: int = MAX_COMPARISON_CANDIDATES,
    generation_mode: GenerationMode | None = None,
) -> tuple[StoredCandidate, ...]:
    """比較対象の Candidate を作成日時の新しい順に最大 limit 件選ぶ。

    親 Job の系列（parent_job_ids は親から祖先までのすべての Job_ID）と、同じ
    API_Client・Owner_ID・Event_Ref の Candidate を重複なしで合わせる。論理削除済みと
    Content_Policy 違反で除いたもの、他の API_Client や Owner のものは含めない。
    proofread では適用しないので空を返す（要件 11.7）。
    """
    if generation_mode == GenerationMode.PROOFREAD or limit < 1:
        return ()
    merged: dict[str, StoredCandidate] = {}
    if parent_job_ids:
        for stored in repo.list_candidates_for_jobs(
            client_id, owner_id, tuple(parent_job_ids), limit=limit
        ):
            merged.setdefault(stored.candidate.candidate_id, stored)
    if event_ref:
        for stored in repo.list_candidates_by_event_ref(
            client_id, owner_id, event_ref, limit=limit
        ):
            merged.setdefault(stored.candidate.candidate_id, stored)
    # 呼び出し元の組に属さないものは、リポジトリの実装にかかわらず取り除く
    owned = [s for s in merged.values() if s.client_id == client_id and s.owner_id == owner_id]
    owned.sort(key=lambda s: (s.created_at, s.candidate.candidate_id), reverse=True)
    return tuple(owned[:limit])


def comparison_candidate_ids(
    repo: JobRepository,
    *,
    client_id: str,
    owner_id: str,
    parent_job_ids: Sequence[str] = (),
    event_ref: str | None = None,
    limit: int = MAX_COMPARISON_CANDIDATES,
    generation_mode: GenerationMode | None = None,
) -> tuple[str, ...]:
    """比較対象の Candidate_ID の一覧（Generation_Job に記録する。要件 11.8）。"""
    selected = select_comparison_candidates(
        repo,
        client_id=client_id,
        owner_id=owner_id,
        parent_job_ids=parent_job_ids,
        event_ref=event_ref,
        limit=limit,
        generation_mode=generation_mode,
    )
    return tuple(s.candidate.candidate_id for s in selected)


def comparison_bodies(
    repo: JobRepository,
    *,
    client_id: str,
    owner_id: str,
    parent_job_ids: Sequence[str] = (),
    event_ref: str | None = None,
    limit: int = MAX_COMPARISON_CANDIDATES,
    generation_mode: GenerationMode | None = None,
) -> tuple[str, ...]:
    """比較対象の本文の一覧（生成モデルへの指示の既出の案 ``previous_bodies`` 用）。"""
    selected = select_comparison_candidates(
        repo,
        client_id=client_id,
        owner_id=owner_id,
        parent_job_ids=parent_job_ids,
        event_ref=event_ref,
        limit=limit,
        generation_mode=generation_mode,
    )
    return tuple(s.candidate.body for s in selected)
