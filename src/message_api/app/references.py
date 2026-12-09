"""Reference_Message の解決（要件 9.1〜9.5、9.7、9.8）。

リクエストの Reference_Input（Candidate_ID または本文）を、実際に使う ReferenceMessage の
一覧に解決する。Result_Envelope の「使った Reference_Message」（要件 9.7）には、この結果を
そのまま記録する。AWS には依存せず、Message_History の参照は ``JobRepository`` port 経由で行う。

Consistency_Warning は ``generation`` と ``proofreading`` の後処理が付ける。その照合は
Event_Info、Bullet_Points、Draft_Message だけを根拠にし、Reference_Message の本文は
照合にも Prompt の素材（``Prompt.reference_bodies``）にしか使わない（要件 12.1）。
"""

from __future__ import annotations

from collections.abc import Sequence

from message_api.api.validation import REFERENCE_BODY_MAX, REFERENCE_MESSAGES_MAX, ReferenceInput
from message_api.app.ports import JobRepository
from message_api.domain.enums import ErrorCode, ReferenceMethod
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem, ReferenceMessage


def validate_reference_inputs(inputs: Sequence[ReferenceInput]) -> None:
    """件数と本文の長さを検証する（要件 9.3、9.4）。

    6 件以上、本文が 1 文字未満または 5,000 文字超、Candidate_ID と本文の両方または
    どちらもない指定は、invalid_request（HTTP 400）の ApiError にする。
    問題はすべて集めて 1 つの応答にまとめる。
    """
    items: list[ErrorItem] = []
    if len(inputs) > REFERENCE_MESSAGES_MAX:
        items.append(
            ErrorItem(
                field="reference_messages",
                reason=(
                    f"{REFERENCE_MESSAGES_MAX} 件以下でなければなりません（現在 {len(inputs)} 件）"
                ),
            )
        )
    for i, ref in enumerate(inputs):
        field = f"reference_messages[{i}]"
        if (ref.candidate_id is None) == (ref.body is None):
            items.append(
                ErrorItem(field=field, reason="candidate_id と body のどちらか一方だけを指定します")
            )
        elif ref.body is not None and not 1 <= len(ref.body) <= REFERENCE_BODY_MAX:
            items.append(
                ErrorItem(
                    field=f"{field}.body",
                    reason=f"1 文字以上 {REFERENCE_BODY_MAX} 文字以下でなければなりません"
                    f"（現在 {len(ref.body)} 文字）",
                )
            )
    if items:
        raise ApiError(
            build_error(
                ErrorCode.INVALID_REQUEST,
                "Reference_Message の指定が正しくありません",
                errors=items,
            )
        )


def resolve_references(
    repo: JobRepository,
    *,
    client_id: str,
    owner_id: str,
    inputs: Sequence[ReferenceInput],
) -> tuple[ReferenceMessage, ...]:
    """Reference_Input の一覧を、使う ReferenceMessage の一覧に解決する。

    - Candidate_ID の指定: 該当 Candidate の本文を使う。Platform は問わない（要件 9.1）。
    - 本文の直接指定: 指定された本文をそのまま使う（要件 9.2）。
    - 入力の順序を保つ。0 件なら空のタプル（要件 9.7）。
    - 存在しない、論理削除済み、Content_Policy 違反で除いた、他の API_Client や Owner_ID の
      Candidate_ID が 1 件でもあれば、reference_not_found（HTTP 400）の ApiError にし、
      該当する Candidate_ID をすべて ``errors`` に並べる。理由の違いは応答に出さない
      （要件 9.5）。呼び出し側は Generation_Job を作る前に呼ぶ。
    """
    validate_reference_inputs(inputs)

    resolved: list[ReferenceMessage] = []
    missing: list[ErrorItem] = []
    for i, ref in enumerate(inputs):
        if ref.body is not None:
            resolved.append(ReferenceMessage(method=ReferenceMethod.DIRECT, body=ref.body))
            continue
        assert ref.candidate_id is not None  # validate_reference_inputs で保証
        stored = repo.get_candidate(ref.candidate_id, client_id)
        if stored is None or stored.client_id != client_id or stored.owner_id != owner_id:
            missing.append(
                ErrorItem(
                    field=f"reference_messages[{i}].candidate_id",
                    reason=f"Candidate_ID {ref.candidate_id} は見つかりません",
                )
            )
            continue
        resolved.append(
            ReferenceMessage(
                method=ReferenceMethod.CANDIDATE_ID,
                body=stored.candidate.body,
                candidate_id=ref.candidate_id,
            )
        )
    if missing:
        raise ApiError(
            build_error(
                ErrorCode.REFERENCE_NOT_FOUND,
                "指定された Reference_Message の Candidate が見つかりません",
                errors=missing,
            )
        )
    return tuple(resolved)


def reference_bodies(references: Sequence[ReferenceMessage]) -> tuple[str, ...]:
    """Prompt.reference_bodies に渡す本文の一覧を返す（文体と構成の手本としてだけ使う。要件 9.6）。

    Reference_Message の言語、文字数、ハッシュタグ数は、後処理の制約に影響しない（要件 9.8）。
    後処理は ``Prompt`` の Platform_Profile と Style_Parameters だけを使うので、
    Reference_Message の有無で変わらない。
    """
    return tuple(r.body for r in references)
