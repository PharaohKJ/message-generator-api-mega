"""アプリ層が外側（DynamoDB など）に求める操作の定義（port）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from message_api.domain.enums import GenerationMode
from message_api.domain.models import Candidate, GenerationJob


class InvalidCursorError(ValueError):
    """カーソルの署名・形式が不正、または別の呼び出し元・検索条件で発行されたもの（要件 8.9）。

    API 層が 400 invalid_request に変換する。
    """


@dataclass(frozen=True)
class StoredCandidate:
    """保存済みの Candidate と、保存時に付けた属性。"""

    candidate: Candidate
    client_id: str
    owner_id: str
    job_id: str
    platform: str
    created_at: datetime
    event_ref: str | None = None


@dataclass(frozen=True)
class CandidateRecord:
    """Message_History の検索結果の 1 件（要件 8.7）。

    ``event_name`` と ``event_ref`` は記録されていなければ None。
    """

    candidate_id: str
    job_id: str
    body: str
    generation_mode: GenerationMode | None
    platform: str
    event_name: str | None
    event_ref: str | None
    created_at: datetime


@dataclass(frozen=True)
class CandidatePage:
    """検索結果の 1 ページ。次のページがある場合だけ ``next_cursor`` を持つ（要件 8.6）。"""

    items: tuple[CandidateRecord, ...]
    next_cursor: str | None = None


class JobRepository(Protocol):
    """Generation_Job と Candidate の保存・取得。

    取得系は、対象が「存在しない」「他の API_Client に属する」「論理削除済み」の
    どの場合も None（空）を返し、呼び出し側が区別できないようにする（要件 1.6、2.7）。
    """

    def put_job(self, client_id: str, owner_id: str, job: GenerationJob, *, ttl_days: int) -> None:
        """Generation_Job を保存する。同じ Job_ID の再保存は上書き（状態の更新）になる。"""
        ...

    def put_candidates(
        self,
        client_id: str,
        owner_id: str,
        job_id: str,
        candidates: Sequence[Candidate],
        *,
        event_ref: str | None,
        platform: str,
        created_at: datetime,
        ttl_days: int,
    ) -> None:
        """Job に属する Candidate をまとめて保存する。"""
        ...

    def get_job(self, job_id: str, client_id: str) -> GenerationJob | None:
        """Job_ID から Generation_Job を引く。"""
        ...

    def get_candidate(self, candidate_id: str, client_id: str) -> StoredCandidate | None:
        """Candidate_ID から Candidate を引く。"""
        ...

    def list_job_candidates(
        self, client_id: str, owner_id: str, job_id: str
    ) -> list[StoredCandidate]:
        """Job に属する Candidate を作成順（古い順）に返す。"""
        ...

    def list_candidates_by_event_ref(
        self, client_id: str, owner_id: str, event_ref: str, *, limit: int
    ) -> list[StoredCandidate]:
        """同じ API_Client・Owner_ID・Event_Ref の Candidate を新しい順に最大 limit 件返す。

        論理削除済み（Content_Policy 違反で除いたものを含む）は含めない。
        """
        ...

    def list_candidates_for_jobs(
        self, client_id: str, owner_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        """指定した Job 群の Candidate を新しい順に最大 limit 件返す。

        論理削除済みと、別の API_Client や Owner の Candidate は含めない。
        """
        ...

    def mark_owner_deleted(
        self,
        client_id: str,
        owner_id: str,
        *,
        deleted_at: datetime,
        as_of: datetime | None = None,
    ) -> int:
        """API_Client と Owner_ID の組の Job と Candidate を論理削除し、印を付けた件数を返す。

        ``as_of``（受付の時点。省略時は deleted_at）より後に作られた項目は対象外。
        対象がなくても例外にせず 0 を返す。
        """
        ...

    def mark_candidates_hidden(
        self,
        client_id: str,
        owner_id: str,
        candidate_ids: Sequence[str],
        *,
        hidden_at: datetime,
    ) -> int:
        """Content_Policy の違反で除いた Candidate を「存在しないもの」にし、件数を返す。"""
        ...

    def search_candidates(
        self,
        client_id: str,
        owner_id: str,
        *,
        platform: str | None = None,
        event_ref: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        keyword: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> CandidatePage:
        """Message_History を作成日時の新しい順に検索する（要件 8）。

        入力が不正なら ValueError、カーソルが不正なら InvalidCursorError を送出する。
        """
        ...
