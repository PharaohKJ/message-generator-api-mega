"""アプリ層が外側（DynamoDB など）に求める操作の定義（port）。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from message_api.domain.enums import GenerationMode
from message_api.domain.models import (
    Candidate,
    ContextSources,
    Document,
    Event,
    GenerationJob,
    InfoItem,
    Project,
    Scope,
    Target,
)


class InvalidCursorError(ValueError):
    """カーソルの署名・形式が不正、または別の呼び出し元・検索条件で発行されたもの（要件 8.9）。

    API 層が 400 invalid_request に変換する。
    """


@dataclass(frozen=True)
class Page[T]:
    """一覧・検索の 1 ページ。次のページがあるときだけ ``next_cursor`` を持つ。"""

    items: tuple[T, ...]
    next_cursor: str | None = None


@dataclass(frozen=True)
class StoredCandidate:
    """保存済みの Candidate と、保存時に付けた属性。

    ``event_id`` は Event を指定しない生成では None。
    """

    candidate: Candidate
    client_id: str
    owner_id: str
    project_id: str
    job_id: str
    platform: str
    generation_mode: GenerationMode | None
    created_at: datetime
    event_id: str | None = None


@dataclass(frozen=True)
class CandidateRecord:
    """生成履歴（Candidate の一覧）の 1 件。Instruction は Job にあるので、``job_id`` で引く。"""

    candidate_id: str
    job_id: str
    project_id: str
    event_id: str | None
    body: str
    generation_mode: GenerationMode | None
    platform: str
    created_at: datetime


class JobRepository(Protocol):
    """Generation_Job と Candidate の保存・取得。すべて Project 配下に置く。
    取得系は、対象が「存在しない」「他の API_Client・Owner・Project に属する」「論理削除済み」の
    どの場合も None（空）を返し、呼び出し側が区別できないようにする。
    Project 自体が存在するかの確認は、呼び出し側（``ProjectRepository``）が行う。
    """

    def put_job(self, scope: Scope, job: GenerationJob, *, ttl_days: int) -> None:
        """Generation_Job を保存する。同じ Job_ID の再保存は上書き（状態の更新）になる。"""
        ...

    def put_candidates(
        self,
        scope: Scope,
        project_id: str,
        job_id: str,
        candidates: Sequence[Candidate],
        *,
        event_id: str | None,
        platform: str,
        generation_mode: GenerationMode,
        created_at: datetime,
        ttl_days: int,
    ) -> None:
        """Job に属する Candidate をまとめて保存する。"""
        ...

    def get_job(self, scope: Scope, project_id: str, job_id: str) -> GenerationJob | None:
        """Job_ID から Generation_Job を引く。"""
        ...

    def get_candidate(
        self, scope: Scope, project_id: str, candidate_id: str
    ) -> StoredCandidate | None:
        """Candidate_ID から Candidate を引く。"""
        ...

    def list_job_candidates(
        self,
        scope: Scope,
        project_id: str,
        job_id: str,
        *,
        created_at: datetime | None = None,
    ) -> list[StoredCandidate]:
        """Job に属する Candidate を作成順（古い順）に返す。

        ``created_at`` に Job の作成日時を渡すと、その前後だけを読む（Candidate は Job の作成日時
        から 1 マイクロ秒ずつずらして保存する）。None なら Project の Candidate 全体から探す。
        """
        ...

    def list_comparison_candidates(
        self, scope: Scope, project_id: str, event_id: str | None, *, limit: int
    ) -> list[StoredCandidate]:
        """同じ Project と Event（Event なしも 1 つの組）の Candidate を、
        新しい順に最大 limit 件返す。
        論理削除済みは含めない。
        """
        ...

    def list_candidates_for_jobs(
        self, scope: Scope, project_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        """指定した Job 群の Candidate を新しい順に最大 limit 件返す。"""
        ...

    def search_candidates(
        self,
        scope: Scope,
        project_id: str,
        *,
        event_id: str | None = None,
        platform: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        keyword: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[CandidateRecord]:
        """Project の生成履歴を作成日時の新しい順に検索する。
        入力が不正なら ValueError、カーソルが不正なら InvalidCursorError を送出する。
        """
        ...


class StorageUnavailableError(Exception):
    """保存先（DynamoDB）が一時的に使えない。API 層が 503 service_unavailable にする。"""


class LimitExceededError(Exception):
    """Info または Document の件数が上限に達した。API 層が 422 resource_limit_exceeded にする。"""


class ConcurrentUpdateError(Exception):
    """同時の書き込みとの競合（version の競合、DynamoDB の TransactionConflict）が、やり直しても
    続いた。API 層が 409 concurrent_update にする。"""


class InvalidEventPeriodError(ValueError):
    """Event の更新で、更新後の ``ends_at`` が ``starts_at`` より前になる。

    片方の日時だけを変えるときは、保存済みのもう片方との組で判定する。判定は、version の条件付き
    更新と同じ読み取りの値で行うので、同時の更新があっても前後が逆の組は保存されない。
    ユースケースが 400 invalid_request（field は ``ends_at``）にする。
    """


class IncompleteDeletionError(Exception):
    """Owner の削除で、すべての Project に印を付け終える前に止めた。

    Lambda の残り時間が少なくなったとき、または同時の書き込みとの競合が続いたときに送出する。
    付けた印はそのまま残り、再度の呼び出しで残りに印を付ける。API 層が 503 service_unavailable
    （retryable=true）にする。``remaining`` は、止めた時点までに読んだ範囲で印を付けていない
    件数（まだ読んでいない Project は含まない）。
    """

    def __init__(self, marked: int, remaining: int) -> None:
        super().__init__(
            f"Owner の削除を終えられませんでした（印 {marked} 件、残り {remaining} 件）"
        )
        self.marked = marked
        self.remaining = remaining


class ProjectRepository(Protocol):
    """Project・Event・Info・Document・Tag の保存と取得。

    データは (API_Client, Owner_ID) の組（``Scope``）の中だけで読み書きし、別の組からは届かない。
    対象が「存在しない」「削除済み」「親が存在しない・削除済み」のどれも、取得・更新系は
    None（または False）を返し、呼び出し側が区別できないようにする。
    Tag は、呼び出し側が ``domain.tags`` で正規化済み（昇順、重複なし）にして渡す。
    カーソルが不正なら InvalidCursorError を送出する。
    """

    def create_project(self, scope: Scope, project: Project, info: Sequence[InfoItem]) -> None:
        """Project と、その Tag の索引、最初の Info を 1 つのトランザクションで保存する。"""
        ...

    def get_project(self, scope: Scope, project_id: str) -> Project | None: ...

    def list_projects(
        self, scope: Scope, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Project]:
        """新しい順。``tags`` があれば、そのすべてを持つ Project だけ（AND）。"""
        ...

    def update_project(
        self,
        scope: Scope,
        project_id: str,
        name: str | None,
        tags: Sequence[str] | None,
        now: datetime,
    ) -> Project | None:
        """渡した項目だけを更新する。version の競合が 3 回続けば ConcurrentUpdateError。"""
        ...

    def delete_project(self, scope: Scope, project_id: str, now: datetime) -> bool:
        """論理削除（根に deleted_at を立てる）。存在しない、または削除済みなら False。"""
        ...

    def create_event(self, scope: Scope, event: Event, info: Sequence[InfoItem]) -> bool:
        """Event を保存する。Project が存在しない、または削除済みなら False。"""
        ...

    def get_event(self, scope: Scope, project_id: str, event_id: str) -> Event | None: ...

    def list_events(
        self, scope: Scope, project_id: str, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Event] | None:
        """Project の Event を新しい順に返す。Project が存在しなければ None。"""
        ...

    def search_events(
        self, scope: Scope, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Event]:
        """Owner 内のすべての Project の Event を、Tag（1 個以上）の AND で検索する。"""
        ...

    def update_event(
        self,
        scope: Scope,
        project_id: str,
        event_id: str,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> Event | None:
        """``changes`` に含まれる項目（name、starts_at、ends_at、tags）だけを更新する。

        starts_at と ends_at は None で消せる。含まれない項目は変えない。
        更新後の ends_at が starts_at より前になるときは InvalidEventPeriodError を送出し、
        何も書かない。
        """
        ...

    def delete_event(self, scope: Scope, project_id: str, event_id: str, now: datetime) -> bool: ...

    def put_info(
        self, scope: Scope, target: Target, key: str, value: str, now: datetime
    ) -> tuple[InfoItem, bool] | None:
        """Info を登録（upsert）する。戻り値は (保存した Info, 新規なら True)。

        持ち主が存在しなければ None。新規で件数が上限なら LimitExceededError。
        """
        ...

    def get_info(self, scope: Scope, target: Target, key: str) -> InfoItem | None: ...

    def list_info(self, scope: Scope, target: Target) -> list[InfoItem] | None:
        """key の昇順。持ち主が存在しなければ None。"""
        ...

    def delete_info(self, scope: Scope, target: Target, key: str) -> bool: ...

    def create_document(self, scope: Scope, target: Target, document: Document) -> bool:
        """持ち主が存在しなければ False。件数が上限なら LimitExceededError。"""
        ...

    def get_document(self, scope: Scope, target: Target, document_id: str) -> Document | None: ...

    def list_documents(self, scope: Scope, target: Target) -> list[Document] | None:
        """作成の古い順。持ち主が存在しなければ None。"""
        ...

    def update_document(
        self,
        scope: Scope,
        target: Target,
        document_id: str,
        title: str | None,
        body: str | None,
        now: datetime,
    ) -> Document | None: ...

    def delete_document(self, scope: Scope, target: Target, document_id: str) -> bool: ...

    def mark_owner_deleted(
        self,
        scope: Scope,
        deleted_at: datetime,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        """Owner の Project の根に ``deleted_at`` を立て、印を付けた件数を返す。
        配下（Event、Info、Document、Job、Candidate）は、Project の根の確認を経由しないと
        届かないので、受付の時点から見えなくなる。すでに印のある Project は数えず、印も
        上書きしない。対象がなくても例外にせず 0 を返す。
        ``should_stop`` が真を返したとき、または同時の書き込みとの競合が続いたときは、
        印を付け終える前に IncompleteDeletionError を送出する。対象は読んだ範囲から順に
        印を付けるので、止めるまでに付けた印は残り、再度の呼び出しは残りから進む。
        """
        ...

    def mark_candidates_hidden(
        self, scope: Scope, project_id: str, candidate_ids: Sequence[str], *, hidden_at: datetime
    ) -> int:
        """Content_Policy の違反で除いた Candidate を「存在しないもの」にし、件数を返す。"""
        ...

    def load_context_sources(
        self, scope: Scope, project_id: str, event_id: str | None
    ) -> ContextSources | None:
        """生成の Context に使う材料を読む。Project または指定の Event が存在しなければ None。"""
        ...
