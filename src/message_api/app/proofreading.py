"""proofread の後処理（要件 5、7.6、7.7、7.12、7.14、12.6）。

生成モデルの校正結果に次の後処理を行い、Candidate 1 件・警告・適用した Proofread_Level・
モデルのメタ情報を返す。AWS にも I/O にも依存しない。モデルと ID 採番関数は引数で受け取る。

1. 変更一覧を検証し、整合しなければ差分から作り直す（要件 5.3〜5.6）。
2. minimal では範囲外の種別の変更を戻す（要件 5.8）。
3. 文字数・ハッシュタグ数の上限を確かめ、standard と rewrite はやり直し・失敗、
   minimal は警告にする（要件 7.6、7.7、7.12、7.14）。
4. Event_Info があれば校正後の本文と Draft_Message を照合する（要件 12.6）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from message_api.app.generation import (
    MAX_RETRY_ROUNDS,
    _consistency_warning,
    _context_texts,
    extract_hashtags,
)
from message_api.app.model_ports import GenerationModel, Prompt
from message_api.domain.consistency import find_consistency_warnings
from message_api.domain.counting import count_text_length
from message_api.domain.enums import (
    ChangeKind,
    ConsistencyTarget,
    ErrorCode,
    GenerationMode,
    ProofreadLevel,
    WarningKind,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.job_state import new_candidate_id
from message_api.domain.models import Candidate, Change, Warning
from message_api.domain.proofread import (
    InvalidChangesError,
    apply_changes,
    build_changes,
    validate_changes,
)

# Proofread_Level の既定（要件 5.7）
DEFAULT_PROOFREAD_LEVEL = ProofreadLevel.STANDARD

# minimal で許す変更の種別（要件 5.8）
MINIMAL_ALLOWED_KINDS = frozenset({ChangeKind.TYPO, ChangeKind.GRAMMAR, ChangeKind.NOTATION})


@dataclass(frozen=True)
class ProofreadResult:
    """後処理を終えた校正の結果。

    ``warnings`` は Result_Envelope に載せる警告（Draft_Message への照合結果）。
    ``input_tokens`` と ``output_tokens`` はやり直しを含む全呼び出しの合計。
    """

    candidate: Candidate
    warnings: tuple[Warning, ...]
    proofread_level: ProofreadLevel
    model_id: str
    input_tokens: int
    output_tokens: int


def _normalize_changes(
    draft: str,
    body: str | None,
    changes: tuple[Change, ...],
    level: ProofreadLevel,
) -> tuple[str, tuple[Change, ...]]:
    """モデルの出力から、整合した（校正後の本文、変更一覧）を作る。

    方式:
    - 本文が None なら、変更一覧の適用結果を本文とする。
    - 変更一覧が検証を通らない（位置・before・重なり・理由・本文との不一致）ときは、
      ``build_changes`` で draft と本文の差分から作り直す（種別は style、理由は既定値）。
    - minimal のときは、範囲外の種別の変更を取り除き（元の文字に戻し）、残した変更の
      適用結果を本文とする。変更は重ならないので、1 件を戻しても他の変更の位置は変わらない。
      作り直した変更は style なので、minimal では差分がすべて戻り、本文は draft になる。
    - 結果として本文は常に ``apply_changes(draft, changes)`` と一致する（要件 5.6）。
    """
    if body is None:
        body = apply_changes(draft, changes)
    try:
        validate_changes(draft, changes, body)
    except InvalidChangesError:
        changes = tuple(build_changes(draft, body))
    if level is ProofreadLevel.MINIMAL:
        kept = tuple(c for c in changes if c.kind in MINIMAL_ALLOWED_KINDS)
        if len(kept) != len(changes):
            changes = kept
            body = apply_changes(draft, changes)
    return body, changes


def proofread_message(
    model: GenerationModel,
    prompt: Prompt,
    *,
    new_id: Callable[[], str] = new_candidate_id,
) -> ProofreadResult:
    """proofread の Candidate 1 件を生成して後処理する。

    ``prompt.proofread_level`` が None のときは standard を適用する（要件 5.7）。
    Candidate は常に 1 件で、候補数や Event_Info の有無に左右されない（要件 5.1）。
    直す箇所がなければ、本文は Draft_Message と同一、変更一覧は空になる（要件 5.9）。

    上限の扱い（要件 7.6、7.7、7.12、7.14）:
    - standard と rewrite: 校正後の本文の文字数が Platform の上限を超える、または
      ハッシュタグ数が Platform の上限を超えるとき、生成を最大 ``MAX_RETRY_ROUNDS``（2）回
      やり直す。各回は同じ指示で再度モデルを呼ぶ。それでも超えれば length_limit_unmet の
      ApiError にする。
    - minimal: やり直さず、失敗にもしない。ハッシュタグは削らず、超過の警告
      （length_exceeded、hashtag_exceeded）を Candidate に付ける。
      なお minimal ではモデルが文字数調整などの範囲外の種別で本文を延ばしても、その変更は
      戻されるので、超過になるのは許された種別の変更や Draft_Message 自体による場合に限る。

    Event_Info があれば、校正後の本文を照合して Candidate の警告にし、Draft_Message への
    照合結果は ``ProofreadResult.warnings`` に分けて返す（要件 12.6）。警告があっても
    Candidate を除かず失敗にしない（要件 12.7）。Event_Info がなければ警告を付けない（要件 12.10）。

    モデルの ModelUnavailableError は握りつぶさず、そのまま呼び出し側に伝える。
    """
    if prompt.generation_mode is not GenerationMode.PROOFREAD:
        raise ValueError("proofread_message は proofread だけに使えます")
    if prompt.draft_message is None:
        raise ValueError("proofread には draft_message が必要です")

    draft = prompt.draft_message
    level = prompt.proofread_level or DEFAULT_PROOFREAD_LEVEL
    profile = prompt.platform_profile
    call_prompt = replace(prompt, proofread_level=level, candidate_count=1)

    input_tokens = 0
    output_tokens = 0
    model_id = ""
    body = draft
    changes: tuple[Change, ...] = ()
    length = 0
    hashtags: tuple[str, ...] = ()
    within_limits = False

    for _ in range(MAX_RETRY_ROUNDS + 1):
        output = model.generate(call_prompt, 1)
        model_id = output.model_id
        input_tokens += output.input_tokens
        output_tokens += output.output_tokens

        body, changes = _normalize_changes(draft, output.proofread_body, output.changes, level)
        length = count_text_length(body, profile)
        hashtags = extract_hashtags(body)
        within_limits = length <= profile.max_length and len(hashtags) <= profile.max_hashtags
        if within_limits or level is ProofreadLevel.MINIMAL:
            break

    warnings: list[Warning] = []
    if not within_limits:
        if level is not ProofreadLevel.MINIMAL:
            raise ApiError(
                build_error(
                    ErrorCode.LENGTH_LIMIT_UNMET,
                    "文字数またはハッシュタグ数の上限以下に校正できませんでした",
                )
            )
        if length > profile.max_length:
            warnings.append(
                Warning(
                    kind=WarningKind.LENGTH_EXCEEDED,
                    message="校正後の本文が文字数の上限を超えています",
                    details={"max_length": profile.max_length, "actual_length": length},
                )
            )
        if len(hashtags) > profile.max_hashtags:
            warnings.append(
                Warning(
                    kind=WarningKind.HASHTAG_EXCEEDED,
                    message="校正後の本文のハッシュタグ数が上限を超えています",
                    details={"max_hashtags": profile.max_hashtags, "actual_count": len(hashtags)},
                )
            )

    # Event_Info がなければ find_consistency_warnings は空を返す（要件 12.10）
    warnings.extend(
        _consistency_warning(w)
        for w in find_consistency_warnings(
            body,
            prompt.event_info,
            url_policy=prompt.include_event_url,
            context_texts=_context_texts(prompt),
        )
    )
    draft_warnings = tuple(
        _consistency_warning(w)
        for w in find_consistency_warnings(
            draft,
            prompt.event_info,
            target=ConsistencyTarget.DRAFT_MESSAGE,
            url_policy=prompt.include_event_url,
            context_texts=_context_texts(prompt),
        )
    )

    candidate = Candidate(
        candidate_id=new_id(),
        body=body,
        hashtags=hashtags,
        length=length,
        warnings=tuple(warnings),
        changes=changes,
    )
    return ProofreadResult(
        candidate=candidate,
        warnings=draft_warnings,
        proofread_level=level,
        model_id=model_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
