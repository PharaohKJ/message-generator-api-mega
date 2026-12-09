"""内容検査の実装の単体テスト（要件 13 の初版の扱い）。"""

from __future__ import annotations

from message_api.infra.content_policy import MockContentPolicy, PassThroughContentPolicy


def test_pass_through_never_reports_violation() -> None:
    policy = PassThroughContentPolicy()
    texts = ["普通の文", "[mock:policy_violation]", ""]
    assert not policy.check_input(texts).has_violation
    assert not policy.check_output(texts).violations
    assert not policy.check_input([]).has_violation


def test_mock_policy_flags_marked_items_by_index() -> None:
    policy = MockContentPolicy()
    result = policy.check_output(
        ["問題なし", "x[mock:policy_violation]", "[mock:policy_violation]"]
    )
    assert result.has_violation
    assert result.violations[0].indices == (1, 2)
    assert not policy.check_input(["問題なし"]).has_violation
