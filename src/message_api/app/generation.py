"""generate と from_bullets の後処理（要件 3、4、6.12、7.5〜7.10、7.14、11、12、14）。

生成モデルの出力に次の後処理を行い、Candidate・警告・モデルのメタ情報を返す。
AWS にも I/O にも依存しない。モデルと ID 採番関数は引数で受け取る。

1. 文字数とハッシュタグ数の上限を超える本文を除く（要件 7.5、7.8、6.12）。
2. 同一 Job 内の重複と、既出の案との重複を除く（要件 3.7、11.3、11.4）。
3. 不足分を再生成する。方式は ``generate_candidates`` の docstring を参照。
4. n に満たなければ不足の警告を付け、1 件もなければ ApiError にする（要件 7.9、7.10、11.5、11.6）。
5. 各 Candidate に、ハッシュタグ、文字数、反映状況、整合性の警告を付ける。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from message_api.app.model_ports import GenerationModel, Prompt
from message_api.domain.consistency import (
    ReferenceText,
    find_consistency_warnings,
    has_datetime_mismatch,
)
from message_api.domain.context import KIND_EVENT_INFO, KIND_PROJECT_INFO
from message_api.domain.counting import count_text_length
from message_api.domain.dedup import filter_new
from message_api.domain.enums import (
    ConsistencyTarget,
    ErrorCode,
    GenerationMode,
    ReflectionStatus,
    WarningKind,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.job_state import new_candidate_id
from message_api.domain.models import (
    BulletReflection,
    Candidate,
    ConsistencyWarning,
    Warning,
)

# 候補数の範囲（要件 3.5）
MIN_CANDIDATE_COUNT = 1
MAX_CANDIDATE_COUNT = 5

# 不足分を再生成するラウンドの最大数（要件 7.14、11.4）
MAX_RETRY_ROUNDS = 2

# 本文中のハッシュタグ。URL の一部（``/#anchor``）や ``&#123;`` は含めない。
_HASHTAG_RE = re.compile(r"(?<![\w/&])#\w+")


@dataclass(frozen=True)
class GenerationResult:
    """後処理を終えた生成の結果。

    ``warnings`` は Result_Envelope に載せる警告（不足の件数など）。
    ``input_tokens`` と ``output_tokens`` はやり直しを含む全呼び出しの合計。
    """

    candidates: tuple[Candidate, ...]
    warnings: tuple[Warning, ...]
    model_id: str
    input_tokens: int
    output_tokens: int


_URL_SPAN_RE = re.compile(r"https?://[\x21-\x7e]+", re.IGNORECASE)


def _hashtag_matches(body: str) -> list[re.Match[str]]:
    """本文中のハッシュタグの一致を現れる順に返す。URL の内側（``?q=#a`` など）は除く。"""
    spans = [m.span() for m in _URL_SPAN_RE.finditer(body)]
    return [
        m
        for m in _HASHTAG_RE.finditer(body)
        if not any(start <= m.start() < end for start, end in spans)
    ]


def extract_hashtags(body: str) -> tuple[str, ...]:
    """本文中のハッシュタグを、本文中の表記のまま、現れる順に取り出す。URL の内側は除く。"""
    return tuple(m.group(0) for m in _hashtag_matches(body))


def hashtag_limit_for(prompt: Prompt) -> int:
    """本文に許すハッシュタグ数の上限。スタイルの指定と Platform の上限の小さいほう。"""
    return min(prompt.style_parameters.hashtag_count, prompt.platform_profile.max_hashtags)


def _squash(text: str) -> str:
    """表記の違い（全角半角、大文字小文字、空白、記号）を除いた比較用の文字列にする。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in "LN")


def default_reflection_judge(body: str, bullet: str) -> bool:
    """既定の反映判定。本文が項目の内容を、表記の違いを除いて含めば反映とする。

    全角半角、大文字小文字、空白、句読点などの記号の違いは無視する。
    限界: 言い換え・要約で盛り込まれた項目（要件 4.7 では反映）は、文字列が一致しないため
    この関数だけでは未反映と判定される。generate_candidates は、これにモデルが答えた
    「盛り込んだ要点の番号」（ModelOutput.reflected_bullets）を合わせて判定する（REQ-08）。
    """
    if bullet.strip() in body:
        return True
    squashed = _squash(bullet)
    return bool(squashed) and squashed in _squash(body)


# 日付・時刻の不一致があった案を作り直させるときの指示（要件 REQ-03）
_DATETIME_CORRECTION_NOTE = (
    "前回の案に、背景資料や指示と一致しない日付・曜日・時刻の記載がありました。"
    "日時は、背景資料と指示に示した日付・曜日・時刻のとおりに書いてください。"
)


def reference_texts(prompt: Prompt, *, include_draft: bool = True) -> tuple[ReferenceText, ...]:
    """整合性の照合で、根拠にする入力の文章。

    Instruction（再生成では追加の指示を含む）、要点、下書き、Context に実際に入れた Info の値と
    Document の本文（切り詰めで除いた部分は含めない）、Project 名と Event 名。
    参考文は根拠にしない。``include_draft`` が偽なら、下書きは根拠に含めない（下書き自身の
    照合で、自分自身を根拠にしないため）。
    """
    texts: list[ReferenceText] = []
    if prompt.instruction:
        texts.append(ReferenceText("instruction", prompt.instruction))
    if prompt.additional_instruction:
        texts.append(ReferenceText("instruction", prompt.additional_instruction))
    texts.extend(
        ReferenceText(f"bullet_points[{i}]", point)
        for i, point in enumerate(prompt.bullet_points or (), start=1)
    )
    if prompt.draft_message and include_draft:
        texts.append(ReferenceText("draft_message", prompt.draft_message))
    context = prompt.context
    texts.append(ReferenceText("project.name", context.project_name))
    if context.event is not None:
        texts.append(ReferenceText("event.name", context.event.name))
    for item in context.items:
        kind = "info" if item.kind in (KIND_EVENT_INFO, KIND_PROJECT_INFO) else "document"
        texts.append(ReferenceText(f"{kind}:{item.name}", item.text))
    return tuple(texts)


def check_consistency(
    body: str, prompt: Prompt, *, target: ConsistencyTarget = ConsistencyTarget.CANDIDATE
) -> list[ConsistencyWarning]:
    """本文（または下書き）を、Event の日時と入力・Context の値と照合する。

    system プロンプトに入れた今日の日付（``prompt.today``）も、日付の根拠に加える。
    """
    texts = reference_texts(prompt, include_draft=target is not ConsistencyTarget.DRAFT_MESSAGE)
    return find_consistency_warnings(
        body,
        prompt.event_range,
        texts,
        target=target,
        today=prompt.today,
        language=prompt.style_parameters.output_language,
    )


def consistency_warning(item: ConsistencyWarning) -> Warning:
    """ConsistencyWarning を Candidate に付ける Warning に包む。"""
    return Warning(kind=WarningKind.CONSISTENCY, message=item.message, consistency=item)


def _has_datetime_mismatch(body: str, prompt: Prompt) -> bool:
    """本文の日付・曜日・時刻が根拠と食い違うかを返す。URL の不一致は含めない。"""
    return has_datetime_mismatch(check_consistency(body, prompt))


def _classify(
    bodies: Sequence[str],
    prior_bodies: Sequence[str],
    prompt: Prompt,
    hashtag_limit: int,
) -> tuple[list[str], list[str], int, int]:
    """本文を後処理し、（残す本文、日時が不一致の本文、上限超過で除いた件数、重複で除いた件数）を返す。

    日時が不一致の本文は上限と重複の検査を通ったものだけで、残す本文には含めない。
    """
    profile = prompt.platform_profile
    within: list[str] = []
    over = 0
    for body in bodies:
        too_long = count_text_length(body, profile) > profile.max_length
        too_many_tags = len(extract_hashtags(body)) > hashtag_limit
        if too_long or too_many_tags:
            over += 1
        else:
            within.append(body)
    kept_idx, removed_idx = filter_new(within, prior_bodies)
    fresh = [within[i] for i in kept_idx]
    consistent = [b for b in fresh if not _has_datetime_mismatch(b, prompt)]
    inconsistent = [b for b in fresh if _has_datetime_mismatch(b, prompt)]
    return consistent, inconsistent, over, len(removed_idx)


def generate_candidates(
    model: GenerationModel,
    prompt: Prompt,
    n: int,
    *,
    previous_bodies: Sequence[str] | None = None,
    new_id: Callable[[], str] = new_candidate_id,
    reflection_judge: Callable[[str, str], bool] = default_reflection_judge,
) -> GenerationResult:
    """generate / from_bullets の Candidate を生成して後処理する。

    Platform_Profile、Style_Parameters、Event_Info、Bullet_Points は ``prompt`` から使う。
    ``previous_bodies`` を省略すると ``prompt.previous_bodies`` を比較対象にする。
    ``n`` は呼び出し側が決める（省略時の既定 3 は呼び出し側で適用する）。

    やり直しの方式: 最初に n 件を生成して後処理し、不足があれば、不足している件数を
    1 回の呼び出しでまとめて再生成する。これを最大 ``MAX_RETRY_ROUNDS``（2）ラウンド行う。
    再生成の指示には、ここまでに残した本文も既出の案として加えて重複を避けさせる。
    1 ラウンドは 1 回の生成呼び出しなので、追加の生成は最大 2 回になる。

    日時の不一致（日付・曜日・時刻）がある案は、残す案に数えずやり直しの対象にする。
    やり直しの指示には、日時を根拠のとおりに書くよう添える。
    ラウンドを使い切っても不足するときだけ、不一致のある案を警告つきで補う。

    不足の扱い（要件 7.9、7.10、11.5、11.6）:
    - 1 件以上残れば、あるだけを返し、不足した件数を length_shortfall と
      duplicate_shortfall の警告に分ける。内訳は、全ラウンドで除いた件数のうち
      上限超過の分を先に length_shortfall に割り当て、残りを duplicate_shortfall にする
      （重複で除いた件数を超える分と、モデルが少なく返した分は length_shortfall にまとめる）。
      返した件数と警告の件数の合計は n に等しい。
    - 1 件も残らなければ ApiError にする。上限超過（文字数・ハッシュタグ）で除いた本文が
      1 件でもあれば length_limit_unmet、なければ no_new_candidate。両方が原因の場合は
      length_limit_unmet を優先する（上限は生成のしかたで解消できる性質の制約で、
      重複より根本の原因とみなす）。

    モデルの ModelUnavailableError は握りつぶさず、そのまま呼び出し側に伝える。
    """
    if prompt.generation_mode not in (GenerationMode.GENERATE, GenerationMode.FROM_BULLETS):
        raise ValueError("generate_candidates は generate と from_bullets だけに使えます")
    if not MIN_CANDIDATE_COUNT <= n <= MAX_CANDIDATE_COUNT:
        raise ValueError(f"候補数は {MIN_CANDIDATE_COUNT} 以上 {MAX_CANDIDATE_COUNT} 以下です")

    profile = prompt.platform_profile
    hashtag_limit = hashtag_limit_for(prompt)
    prior = tuple(prompt.previous_bodies if previous_bodies is None else previous_bodies)

    kept: list[str] = []
    reflected_by_body: dict[str, tuple[int, ...] | None] = {}
    # 日時が不一致の案。やり直しても置き換えられなかったときだけ、警告つきで返す
    fallback: list[str] = []
    total_over = 0
    total_dup = 0
    input_tokens = 0
    output_tokens = 0
    model_id = ""

    needed = n
    for _ in range(MAX_RETRY_ROUNDS + 1):
        call_prompt = replace(
            prompt,
            previous_bodies=prior + tuple(kept) + tuple(fallback),
            candidate_count=needed,
            correction_notes=(_DATETIME_CORRECTION_NOTE,) if fallback else (),
        )
        output = model.generate(call_prompt, needed)
        model_id = output.model_id
        input_tokens += output.input_tokens
        output_tokens += output.output_tokens

        bodies = list(output.candidates)
        # モデルが答えた、盛り込み済みの要点の番号（from_bullets）。後処理後の本文に結び付ける
        for body, numbers in zip(bodies, output.reflected_bullets, strict=False):
            # 同じ本文が複数あるときは、先頭の案の答えだけを使う（答えがなければ None のまま）
            reflected_by_body.setdefault(body, numbers)
        fresh, inconsistent, over, dup = _classify(
            bodies, prior + tuple(kept) + tuple(fallback), prompt, hashtag_limit
        )
        total_over += over
        total_dup += dup
        kept.extend(fresh[:needed])
        fallback.extend(inconsistent)
        needed = n - len(kept)
        if needed <= 0:
            break
    if len(kept) < n and fallback:
        # 日時の不一致は警告で伝える（要件 12.7）。やり直しても直らなかった案だけを使う
        kept.extend(fallback[: n - len(kept)])

    warnings: list[Warning] = []
    if not kept:
        if total_over > 0 or total_dup == 0:
            code = ErrorCode.LENGTH_LIMIT_UNMET
            message = "文字数またはハッシュタグ数の上限以下の案を生成できませんでした"
        else:
            code = ErrorCode.NO_NEW_CANDIDATE
            message = "既出の案と異なる案を生成できませんでした"
        raise ApiError(build_error(code, message))

    shortage = n - len(kept)
    if shortage > 0:
        # 上限超過で除いた件数を先に長さ側へ割り当て、残りを重複側（除いた件数が上限）へ回す
        duplicate_part = min(shortage - min(shortage, total_over), total_dup)
        length_part = shortage - duplicate_part
        if length_part > 0:
            warnings.append(
                Warning(
                    kind=WarningKind.LENGTH_SHORTFALL,
                    message="文字数またはハッシュタグ数の上限のため、案が不足しました",
                    details={"shortfall": length_part, "max_length": profile.max_length},
                )
            )
        if duplicate_part > 0:
            warnings.append(
                Warning(
                    kind=WarningKind.DUPLICATE_SHORTFALL,
                    message="既出の案との重複のため、案が不足しました",
                    details={"shortfall": duplicate_part},
                )
            )

    candidates = tuple(
        _build_candidate(body, prompt, new_id, reflection_judge, reflected_by_body.get(body))
        for body in kept
    )
    return GenerationResult(
        candidates=candidates,
        warnings=tuple(warnings),
        model_id=model_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def _build_candidate(
    body: str,
    prompt: Prompt,
    new_id: Callable[[], str],
    reflection_judge: Callable[[str, str], bool],
    model_reflected: tuple[int, ...] | None = None,
) -> Candidate:
    """本文から Candidate を組み立てる（ハッシュタグ、文字数、反映状況、整合性の警告）。

    要点は、``reflection_judge`` が反映と判定するか、モデルが盛り込んだと答えた
    番号（``model_reflected``）に入っていれば反映とする（REQ-08）。
    """
    reflections: tuple[BulletReflection, ...] | None = None
    if prompt.generation_mode is GenerationMode.FROM_BULLETS:
        # 項目と同じ件数・同じ順で並べる。番号は先頭を 1 とする（要件 4.3）。
        reflections = tuple(
            BulletReflection(
                index=i,
                status=(
                    ReflectionStatus.REFLECTED
                    if i in (model_reflected or ()) or reflection_judge(body, bullet)
                    else ReflectionStatus.NOT_REFLECTED
                ),
            )
            for i, bullet in enumerate(prompt.bullet_points or (), start=1)
        )
    # 警告があっても Candidate は除かない（要件 12.7）。
    warnings = tuple(consistency_warning(w) for w in check_consistency(body, prompt))
    return Candidate(
        candidate_id=new_id(),
        body=body,
        hashtags=extract_hashtags(body),
        length=count_text_length(body, prompt.platform_profile),
        warnings=warnings,
        bullet_reflections=reflections,
    )
