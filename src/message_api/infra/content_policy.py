"""内容検査の実装（要件 13）。"""

from __future__ import annotations

from message_api.app.model_ports import PolicyResult, PolicyViolation

# Mock_Model が本文に含める、違反の再現用のしるし
POLICY_VIOLATION_MARK = "[mock:policy_violation]"
# MockContentPolicy が返す違反の分類
MOCK_VIOLATION_CATEGORY = "mock_violation"


class PassThroughContentPolicy:
    """常に「違反なし」を返す素通りの実装。

    Content_Policy は初版では作らない。あとで Bedrock Guardrails の実装に差し替える。
    """

    def check_input(self, texts: list[str]) -> PolicyResult:
        return PolicyResult()

    def check_output(self, bodies: list[str]) -> PolicyResult:
        return PolicyResult()


class MockContentPolicy:
    """しるし ``[mock:policy_violation]`` を含む文を違反と判定する検査の偽実装。

    Guardrails を有効にしたときの違反の再現用。初版では組み込まない。
    """

    def check_input(self, texts: list[str]) -> PolicyResult:
        return self._check(texts)

    def check_output(self, bodies: list[str]) -> PolicyResult:
        return self._check(bodies)

    @staticmethod
    def _check(items: list[str]) -> PolicyResult:
        indices = tuple(i for i, text in enumerate(items) if POLICY_VIOLATION_MARK in text)
        if not indices:
            return PolicyResult()
        return PolicyResult((PolicyViolation(MOCK_VIOLATION_CATEGORY, indices),))
