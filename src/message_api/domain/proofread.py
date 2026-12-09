"""校正の変更一覧の適用と検証（要件 5.3、5.5、5.6、5.9）。

位置はコードポイント単位で 0 起点、範囲は半開区間 [start, end)。
Python の str はコードポイント単位なので、スライスをそのまま使える。
"""

from __future__ import annotations

from collections.abc import Sequence
from difflib import SequenceMatcher

from message_api.domain.enums import ChangeKind
from message_api.domain.models import Change

# 変更の理由の長さ（コードポイント数、要件 5.3）
REASON_MIN_LENGTH = 1
REASON_MAX_LENGTH = 200

_DEFAULT_REASON = "表現を整えました"


class InvalidChangesError(ValueError):
    """変更一覧が要件 5.3、5.5、5.6 を満たさないときの例外。"""


def apply_changes(draft: str, changes: Sequence[Change]) -> str:
    """変更一覧を Draft_Message に適用した結果（校正後の本文）を返す。

    変更は開始位置の昇順で、範囲が重ならない前提とする（検証は validate_changes）。
    変更が空なら draft をそのまま返す（要件 5.9）。
    """
    parts: list[str] = []
    cursor = 0
    for change in changes:
        parts.append(draft[cursor : change.start])
        parts.append(change.after)
        cursor = change.end
    parts.append(draft[cursor:])
    return "".join(parts)


def validate_changes(
    draft: str,
    changes: Sequence[Change],
    proofread_body: str | None = None,
) -> None:
    """変更一覧を検証し、違反があれば InvalidChangesError（ValueError の派生）を出す。

    検証する内容:
    - 位置が 0 <= start <= end <= len(draft) に収まる。
    - draft[start:end] が before と一致する（要件 5.5）。
    - 開始位置の昇順に並び、範囲が重ならない（要件 5.3、5.6）。
    - 理由が 1 文字以上 200 文字以下で、種別が ChangeKind である（要件 5.3）。
    - proofread_body を渡したとき、適用結果がそれと一致する（要件 5.6）。
    """
    previous_end = 0
    for index, change in enumerate(changes):
        if not isinstance(change.kind, ChangeKind):
            raise InvalidChangesError(f"変更 {index}: 種別が ChangeKind ではありません")
        if not REASON_MIN_LENGTH <= len(change.reason) <= REASON_MAX_LENGTH:
            raise InvalidChangesError(
                f"変更 {index}: 理由は {REASON_MIN_LENGTH} 文字以上"
                f" {REASON_MAX_LENGTH} 文字以下にしてください"
            )
        if not 0 <= change.start <= change.end <= len(draft):
            raise InvalidChangesError(
                f"変更 {index}: 位置 [{change.start}, {change.end}) が本文の範囲外です"
            )
        if draft[change.start : change.end] != change.before:
            raise InvalidChangesError(f"変更 {index}: before が本文の該当範囲と一致しません")
        if change.start < previous_end:
            raise InvalidChangesError(f"変更 {index}: 範囲が前の変更と重なる、または順序が不正です")
        previous_end = change.end

    if proofread_body is not None and apply_changes(draft, changes) != proofread_body:
        raise InvalidChangesError("変更一覧の適用結果が校正後の本文と一致しません")


def build_changes(draft: str, proofread_body: str) -> list[Change]:
    """draft と校正後の本文の差分から、重ならない変更の一覧を作る。

    種別は style、理由は既定の文字列にする。呼び出し側が必要に応じて差し替える。
    """
    matcher = SequenceMatcher(None, draft, proofread_body, autojunk=False)
    return [
        Change(
            before=draft[i1:i2],
            after=proofread_body[j1:j2],
            start=i1,
            end=i2,
            kind=ChangeKind.STYLE,
            reason=_DEFAULT_REASON,
        )
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]
