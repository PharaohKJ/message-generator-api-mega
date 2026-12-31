"""生成履歴の一覧と Candidate 取得の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.app.candidate_query import get_candidate, search_candidates
from message_api.app.ports import CandidateRecord, InvalidCursorError, Page, StoredCandidate
from message_api.domain.enums import GenerationMode
from message_api.domain.errors import ApiError
from message_api.domain.models import Candidate, Project, Scope

T0 = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope("client", "owner")
PID = "prj_1"


def _stored() -> StoredCandidate:
    return StoredCandidate(
        candidate=Candidate(candidate_id="c1", body="本文", hashtags=("#a",), length=2),
        client_id="client",
        owner_id="owner",
        project_id=PID,
        job_id="j1",
        platform="x",
        generation_mode=GenerationMode.FROM_BULLETS,
        created_at=T0,
        event_id="evt_1",
    )


class FakeRepo:
    """検索と取得だけを持つ簡易なフェイク。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.page: Page[CandidateRecord] = Page(items=())
        self.cursor_error = False
        self.stored: StoredCandidate | None = None

    def search_candidates(self, scope: Scope, project_id: str, **kwargs: Any) -> Page[Any]:
        if self.cursor_error:
            raise InvalidCursorError("不正")
        self.calls.append({"scope": scope, "project_id": project_id, **kwargs})
        return self.page

    def get_candidate(
        self, scope: Scope, project_id: str, candidate_id: str
    ) -> StoredCandidate | None:
        if self.stored is None or scope.client_id != "client" or candidate_id != "c1":
            return None
        return self.stored if project_id == PID else None


class FakeProjects:
    def __init__(self, alive: bool = True) -> None:
        self.alive = alive

    def get_project(self, scope: Scope, project_id: str) -> Project | None:
        return Project(project_id, "p", (), 1, T0, T0) if self.alive else None


def _search(repo: FakeRepo, query: dict[str, list[str]], alive: bool = True) -> Any:
    return search_candidates(repo, FakeProjects(alive), SCOPE, PID, query)  # type: ignore[arg-type]


def _invalid_fields(repo: FakeRepo, query: dict[str, list[str]]) -> set[str]:
    with pytest.raises(ApiError) as info:
        _search(repo, query)
    assert info.value.http_status == 400
    assert info.value.error.error_code.value == "invalid_request"
    assert repo.calls == []
    return {item.field for item in info.value.error.errors}


def test_該当がなければ空の一覧と_next_cursor_なしを返す() -> None:
    response = _search(FakeRepo(), {})
    assert response.status == 200
    assert response.body == {"items": []}


def test_既定の件数は_50_で_条件を_repo_に渡す() -> None:
    repo = FakeRepo()
    _search(
        repo,
        {
            "platform": ["x"],
            "event_id": ["evt_1"],
            "q": ["祭"],
            "created_from": ["2025-01-01T00:00:00+09:00"],
            "created_to": ["2025-02-01T00:00:00Z"],
            "cursor": ["abc.def"],
        },
    )
    call = repo.calls[0]
    assert (call["scope"], call["project_id"]) == (SCOPE, PID)
    assert call["platform"] == "x" and call["event_id"] == "evt_1" and call["keyword"] == "祭"
    assert call["limit"] == 50 and call["cursor"] == "abc.def"
    assert call["created_from"].utcoffset() is not None
    assert call["created_from"] < call["created_to"]


def test_limit_は_1_から_100_まで() -> None:
    repo = FakeRepo()
    _search(repo, {"limit": ["100"]})
    assert repo.calls[0]["limit"] == 100
    for bad in ("0", "101", "x", "-1"):
        assert _invalid_fields(FakeRepo(), {"limit": [bad]}) == {"limit"}


def test_不正な条件はすべて集めて_400() -> None:
    fields = _invalid_fields(
        FakeRepo(),
        {
            "q": ["x" * 201],
            "platform": [""],
            "event_id": ["e" * 129],
            "created_from": ["2025-01-01"],
            "created_to": ["bad"],
            "limit": ["0"],
        },
    )
    assert fields == {"q", "platform", "event_id", "created_from", "created_to", "limit"}


def test_終了日時が開始日時より前なら_400() -> None:
    query = {"created_from": ["2025-02-01T00:00:00Z"], "created_to": ["2025-01-01T00:00:00Z"]}
    assert _invalid_fields(FakeRepo(), query) == {"created_to"}


def test_不正なカーソルは_400() -> None:
    repo = FakeRepo()
    repo.cursor_error = True
    with pytest.raises(ApiError) as info:
        _search(repo, {"cursor": ["abc.def"]})
    assert info.value.http_status == 400
    assert [e.field for e in info.value.error.errors] == ["cursor"]


def test_project_がなければ_404() -> None:
    repo = FakeRepo()
    with pytest.raises(ApiError) as info:
        _search(repo, {}, alive=False)
    assert info.value.http_status == 404
    assert repo.calls == []


def test_結果の項目と_next_cursor_を返す() -> None:
    repo = FakeRepo()
    record = CandidateRecord("c1", "j1", PID, "evt_1", "本文", GenerationMode.GENERATE, "x", T0)
    repo.page = Page(items=(record,), next_cursor="next")
    body = _search(repo, {}).body
    assert body["next_cursor"] == "next"
    assert body["items"] == [
        {
            "candidate_id": "c1",
            "job_id": "j1",
            "project_id": PID,
            "event_id": "evt_1",
            "body": "本文",
            "generation_mode": "generate",
            "platform": "x",
            "created_at": T0.isoformat(),
        }
    ]


def _get(repo: FakeRepo, candidate_id: str = "c1", alive: bool = True) -> Any:
    return get_candidate(repo, FakeProjects(alive), SCOPE, PID, candidate_id)  # type: ignore[arg-type]


def test_candidate_の取得は本文と_job_project_event_の情報を返す() -> None:
    repo = FakeRepo()
    repo.stored = _stored()
    response = _get(repo)
    assert response.status == 200
    body = response.body
    assert body["candidate_id"] == "c1" and body["body"] == "本文"
    assert body["job_id"] == "j1" and body["project_id"] == PID and body["event_id"] == "evt_1"
    assert body["generation_mode"] == "from_bullets" and body["platform"] == "x"
    assert body["created_at"] == T0.isoformat()


def test_candidate_が見つからなければ_404_で理由を区別しない() -> None:
    repo = FakeRepo()
    repo.stored = _stored()
    bodies = []
    for candidate_id, alive in (("none", True), ("c1", False)):
        with pytest.raises(ApiError) as info:
            _get(repo, candidate_id, alive)
        assert info.value.http_status == 404
        bodies.append(info.value.error.to_dict())
    other = FakeRepo()
    with pytest.raises(ApiError) as info:
        _get(other)
    assert info.value.http_status == 404
    # 存在しない Candidate、別の Owner の Candidate は同じ応答。Project がなければ、
    # Project が見つからないことを示す（Project の有無は Project の取得でも分かる）
    assert bodies[0] == info.value.error.to_dict()
    assert bodies[1]["error_code"] == bodies[0]["error_code"] == "not_found"
