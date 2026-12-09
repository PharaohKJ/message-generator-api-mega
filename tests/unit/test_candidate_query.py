"""Message_History の一覧と Candidate 取得の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.api.dispatcher import CallerContext
from message_api.app.candidate_query import get_candidate, search_candidates
from message_api.app.ports import (
    CandidatePage,
    CandidateRecord,
    InvalidCursorError,
    StoredCandidate,
)
from message_api.domain.enums import GenerationMode, JobStatus, MessageType
from message_api.domain.errors import ApiError
from message_api.domain.models import (
    Candidate,
    EventInfo,
    GenerationJob,
    JobInput,
    StyleParameters,
)

T0 = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)
CALLER = CallerContext(api_client_id="client")


def _job() -> GenerationJob:
    return GenerationJob(
        job_id="j1",
        api_client_id="client",
        owner_id="owner",
        status=JobStatus.SUCCEEDED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(event_info=EventInfo(event_ref="ev1", event_name="春祭り")),
        style_parameters=StyleParameters("friendly", "da", "short", "few", 1, "ja"),
        created_at=T0,
        updated_at=T0,
    )


def _stored() -> StoredCandidate:
    return StoredCandidate(
        candidate=Candidate(candidate_id="c1", body="本文", hashtags=("#a",), length=2),
        client_id="client",
        owner_id="owner",
        job_id="j1",
        platform="x",
        created_at=T0,
        event_ref="ev1",
    )


class FakeRepo:
    """検索と取得だけを持つ簡易なフェイク。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.page = CandidatePage(items=())
        self.cursor_error = False
        self.stored: StoredCandidate | None = None
        self.job: GenerationJob | None = None

    def search_candidates(self, client_id: str, owner_id: str, **kwargs: Any) -> CandidatePage:
        if self.cursor_error:
            raise InvalidCursorError("不正")
        self.calls.append({"client_id": client_id, "owner_id": owner_id, **kwargs})
        return self.page

    def get_candidate(self, candidate_id: str, client_id: str) -> StoredCandidate | None:
        if self.stored is None or client_id != "client" or candidate_id != "c1":
            return None
        return self.stored

    def get_job(self, job_id: str, client_id: str) -> GenerationJob | None:
        return self.job


def _search(repo: FakeRepo, query: dict[str, str]) -> Any:
    return search_candidates(repo, CALLER, query)  # type: ignore[arg-type]


def _invalid_fields(repo: FakeRepo, query: dict[str, str]) -> set[str]:
    with pytest.raises(ApiError) as info:
        _search(repo, query)
    assert info.value.http_status == 400
    assert info.value.error.error_code.value == "invalid_request"
    assert repo.calls == []
    return {item.field for item in info.value.error.errors}


def test_該当がなければ空の一覧と_next_cursor_なしを返す() -> None:
    response = _search(FakeRepo(), {"owner_id": "owner"})
    assert response.status == 200
    assert response.body == {"items": [], "next_cursor": None}


def test_既定の件数は_20_で_条件を_repo_に渡す() -> None:
    repo = FakeRepo()
    _search(
        repo,
        {
            "owner_id": "owner",
            "platform": "x",
            "event_ref": "ev1",
            "keyword": "祭",
            "created_from": "2025-01-01T00:00:00+09:00",
            "created_to": "2025-02-01T00:00:00Z",
            "cursor": "abc.def",
        },
    )
    call = repo.calls[0]
    assert call["client_id"] == "client"
    assert call["owner_id"] == "owner"
    assert call["limit"] == 20
    assert (call["platform"], call["event_ref"], call["keyword"]) == ("x", "ev1", "祭")
    assert call["created_from"].utcoffset() is not None
    assert call["cursor"] == "abc.def"


def test_検索結果の項目と_next_cursor_を返し_記録のない項目は_null() -> None:
    repo = FakeRepo()
    repo.page = CandidatePage(
        items=(
            CandidateRecord("c1", "j1", "本文", GenerationMode.GENERATE, "x", "春祭り", "ev1", T0),
            CandidateRecord("c2", "j2", "別", None, "x", None, None, T0),
        ),
        next_cursor="next",
    )
    response = _search(repo, {"owner_id": "owner", "limit": "2"})
    assert repo.calls[0]["limit"] == 2
    assert response.body["next_cursor"] == "next"
    first, second = response.body["items"]
    assert first == {
        "candidate_id": "c1",
        "job_id": "j1",
        "body": "本文",
        "generation_mode": "generate",
        "platform": "x",
        "event_name": "春祭り",
        "event_ref": "ev1",
        "created_at": "2025-01-01T09:00:00+00:00",
    }
    assert second["event_name"] is None and second["event_ref"] is None


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({}, "owner_id"),
        ({"owner_id": ""}, "owner_id"),
        ({"owner_id": "o" * 129}, "owner_id"),
        ({"owner_id": "o", "limit": "0"}, "limit"),
        ({"owner_id": "o", "limit": "101"}, "limit"),
        ({"owner_id": "o", "limit": "abc"}, "limit"),
        ({"owner_id": "o", "keyword": ""}, "keyword"),
        ({"owner_id": "o", "keyword": "あ" * 101}, "keyword"),
        ({"owner_id": "o", "event_ref": ""}, "event_ref"),
        ({"owner_id": "o", "created_from": "2025-01-01"}, "created_from"),
        ({"owner_id": "o", "created_to": "2025-01-01T00:00:00"}, "created_to"),
        ({"owner_id": "o", "created_from": "ほげ"}, "created_from"),
        ({"owner_id": "o", "cursor": ""}, "cursor"),
    ],
)
def test_不正な条件は_400_で項目名を示す(query: dict[str, str], field: str) -> None:
    assert field in _invalid_fields(FakeRepo(), query)


def test_終了日時が開始日時より前なら_created_to_を示す() -> None:
    fields = _invalid_fields(
        FakeRepo(),
        {
            "owner_id": "o",
            "created_from": "2025-01-02T00:00:00Z",
            "created_to": "2025-01-01T00:00:00Z",
        },
    )
    assert fields == {"created_to"}


def test_複数の問題は項目ごとにまとめて返す() -> None:
    assert _invalid_fields(FakeRepo(), {"limit": "0", "keyword": ""}) == {
        "owner_id",
        "limit",
        "keyword",
    }


def test_境界値の件数とキーワード長は受理する() -> None:
    repo = FakeRepo()
    _search(repo, {"owner_id": "o", "limit": "100", "keyword": "あ" * 100})
    _search(repo, {"owner_id": "o", "limit": "1", "keyword": "a"})
    assert [c["limit"] for c in repo.calls] == [100, 1]


def test_不正なカーソルは_400_で_cursor_を示す() -> None:
    repo = FakeRepo()
    repo.cursor_error = True
    with pytest.raises(ApiError) as info:
        _search(repo, {"owner_id": "o", "cursor": "x.y"})
    assert info.value.http_status == 400
    assert [i.field for i in info.value.error.errors] == ["cursor"]


def test_candidate_の取得はジョブの情報を加えて返す() -> None:
    repo = FakeRepo()
    repo.stored = _stored()
    repo.job = _job()
    response = get_candidate(repo, CALLER, "c1")  # type: ignore[arg-type]
    assert response.status == 200
    body = response.body
    assert body["candidate_id"] == "c1"
    assert body["hashtags"] == ["#a"]
    assert body["length"] == 2
    assert body["warnings"] == []
    assert body["job_id"] == "j1"
    assert body["generation_mode"] == "generate"
    assert body["platform"] == "x"
    assert body["event_name"] == "春祭り"
    assert body["event_ref"] == "ev1"
    assert body["created_at"] == "2025-01-01T09:00:00+00:00"


def test_存在しない_他の_client_は同じ_404_になる() -> None:
    repo = FakeRepo()
    repo.stored = _stored()
    repo.job = _job()
    results = []
    for caller, candidate_id in [
        (CALLER, "nope"),
        (CallerContext(api_client_id="other"), "c1"),
    ]:
        with pytest.raises(ApiError) as info:
            get_candidate(repo, caller, candidate_id)  # type: ignore[arg-type]
        results.append((info.value.http_status, info.value.error.to_dict()))
    assert results[0] == results[1]
    assert results[0][0] == 404
    assert results[0][1]["error_code"] == "not_found"
    assert results[0][1]["retryable"] is False
