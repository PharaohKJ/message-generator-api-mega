"""Reference_Message の解決のテスト（要件 9.1〜9.5、9.7）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from message_api.api.validation import ReferenceInput
from message_api.app.ports import StoredCandidate
from message_api.app.references import reference_bodies, resolve_references
from message_api.domain.enums import ErrorCode, ReferenceMethod
from message_api.domain.errors import ApiError
from message_api.domain.models import Candidate, Scope

NOW = datetime(2025, 1, 1, tzinfo=UTC)


SCOPE = Scope("c1", "o1")
PID = "prj_1"


def _stored(
    cid: str, body: str, client: str = "c1", owner: str = "o1", platform: str = "x", pid: str = PID
):
    cand = Candidate(candidate_id=cid, body=body, hashtags=(), length=len(body))
    return StoredCandidate(
        candidate=cand,
        client_id=client,
        owner_id=owner,
        project_id=pid,
        job_id="j",
        platform=platform,
        generation_mode=None,
        created_at=NOW,
    )


class FakeRepo:
    """get_candidate だけを持つフェイク。別の組・別の Project の Candidate は None を返す。"""

    def __init__(self, *stored: StoredCandidate) -> None:
        self._by_id = {s.candidate.candidate_id: s for s in stored}

    def get_candidate(self, scope: Scope, project_id: str, candidate_id: str):
        s = self._by_id.get(candidate_id)
        if s is None:
            return None
        same = (s.client_id, s.owner_id, s.project_id) == (
            scope.client_id,
            scope.owner_id,
            project_id,
        )
        return s if same else None


def _resolve(repo, inputs):
    return resolve_references(repo, SCOPE, PID, inputs=inputs)


def test_resolves_candidate_and_direct_in_order() -> None:
    repo = FakeRepo(_stored("cand-1", "過去の本文", platform="instagram"))
    result = _resolve(repo, [ReferenceInput(body="直接"), ReferenceInput(candidate_id="cand-1")])
    assert [r.method for r in result] == [ReferenceMethod.DIRECT, ReferenceMethod.CANDIDATE_ID]
    assert result[0].candidate_id is None
    assert result[1].candidate_id == "cand-1"
    assert reference_bodies(result) == ("直接", "過去の本文")


def test_empty_inputs_give_empty_list() -> None:
    assert _resolve(FakeRepo(), []) == ()


def test_missing_and_foreign_candidates_have_same_shape() -> None:
    repo = FakeRepo(
        _stored("other-owner", "a", owner="o2"),
        _stored("other-client", "b", client="c2"),
        _stored("other-project", "d", pid="prj_2"),
        _stored("ok", "c"),
    )
    with pytest.raises(ApiError) as exc:
        _resolve(
            repo,
            [
                ReferenceInput(candidate_id="nope"),
                ReferenceInput(candidate_id="ok"),
                ReferenceInput(candidate_id="other-owner"),
                ReferenceInput(candidate_id="other-client"),
                ReferenceInput(candidate_id="other-project"),
            ],
        )
    err = exc.value.error
    assert err.error_code is ErrorCode.REFERENCE_NOT_FOUND
    assert not err.retryable
    assert [i.field for i in err.errors] == [
        "reference_messages[0].candidate_id",
        "reference_messages[2].candidate_id",
        "reference_messages[3].candidate_id",
        "reference_messages[4].candidate_id",
    ]
    # 存在しない場合と他の組の場合で理由の形が同じ
    assert {i.reason.split(" ", 2)[2] for i in err.errors} == {"は見つかりません"}


@pytest.mark.parametrize(
    "inputs",
    [
        [ReferenceInput(body="x")] * 6,
        [ReferenceInput(body="")],
        [ReferenceInput(body="あ" * 5001)],
        [ReferenceInput()],
        [ReferenceInput(candidate_id="a", body="b")],
    ],
)
def test_invalid_inputs_are_rejected(inputs) -> None:
    with pytest.raises(ApiError) as exc:
        _resolve(FakeRepo(), inputs)
    assert exc.value.error.error_code is ErrorCode.INVALID_REQUEST


def test_boundaries_are_accepted() -> None:
    inputs = [ReferenceInput(body="a")] * 4 + [ReferenceInput(body="あ" * 5000)]
    assert len(_resolve(FakeRepo(), inputs)) == 5
