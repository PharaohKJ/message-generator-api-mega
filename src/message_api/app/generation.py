"""generate と from_bullets の後処理（要件 3、4、6.12、7.5〜7.10、7.14、11、12）。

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
from datetime import datetime

from message_api.app.model_ports import GenerationModel, Prompt
from message_api.domain.consistency import find_consistency_warnings
from message_api.domain.counting import count_text_length
from message_api.domain.datetime_format import format_datetime_with_weekday
from message_api.domain.dedup import filter_new
from message_api.domain.enums import (
    ConsistencyKind,
    ConsistencyTarget,
    ConsistencyValueType,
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
    """本文に許すハッシュタグ数の上限。固定ハッシュタグがあれば、その数も含める（REQ-02）。"""
    max_hashtags = prompt.platform_profile.max_hashtags
    count = prompt.style_parameters.hashtag_count
    fixed = prompt.fixed_hashtags
    if not fixed:
        return min(count, max_hashtags)
    extra = count if prompt.allow_additional_hashtags else 0
    return min(len(fixed) + extra, max_hashtags)


def apply_fixed_hashtags(body: str, prompt: Prompt) -> str:
    """固定ハッシュタグを本文に反映する（REQ-02）。

    固定ハッシュタグの指定がなければ本文をそのまま返す。指定があるときは、
    ``allow_additional_hashtags`` が偽なら固定ハッシュタグ以外のハッシュタグを本文から除き、
    本文にない固定ハッシュタグを末尾に足す（末尾の行がハッシュタグだけならその行に続ける）。
    ハッシュタグの大文字と小文字は区別しない。
    """
    fixed = prompt.fixed_hashtags
    if not fixed:
        return body
    keys = {tag.casefold() for tag in fixed}
    if not prompt.allow_additional_hashtags:
        pieces: list[str] = []
        position = 0
        for match in _hashtag_matches(body):
            if match.group(0).casefold() not in keys:
                pieces.append(body[position : match.start()])
                position = match.end()
        pieces.append(body[position:])
        body = "".join(pieces)
        body = re.sub(r"(?m)^[ \t　]+|[ \t　]+$", "", body)
        body = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
    present = {tag.casefold() for tag in extract_hashtags(body)}
    missing = [tag for tag in fixed if tag.casefold() not in present]
    if not missing:
        return body
    if not body.strip():
        return " ".join(missing)
    lines = body.rstrip().split("\n")
    tokens = lines[-1].split()
    if tokens and all(token.startswith("#") for token in tokens):
        lines[-1] = f"{lines[-1].rstrip()} {' '.join(missing)}"
        return "\n".join(lines)
    return f"{body.rstrip()}\n{' '.join(missing)}"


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
    "前回の案に、イベント情報と一致しない日付・曜日・時刻の記載がありました。"
    "日時は、イベント情報に示した日付・曜日・時刻のとおりに書いてください。"
)


def _context_texts(prompt: Prompt) -> tuple[tuple[str, str], ...]:
    """整合性の照合で、不一致にしない候補として使う入力の文章。

    今回の案内内容（REQ-01）と、プロジェクトの関連 URL（REQ-09）。
    """
    texts: list[tuple[str, str]] = []
    if prompt.content_instruction:
        texts.append(("content_instruction", prompt.content_instruction))
    if prompt.project_context:
        texts.extend(("project_context", r.url) for r in prompt.project_context.related_urls)
    return tuple(texts)


def _has_datetime_mismatch(body: str, prompt: Prompt) -> bool:
    """本文の日付・曜日・時刻が Event_Info と食い違うかを返す。URL の不一致は含めない。"""
    return any(
        w.kind is ConsistencyKind.MISMATCH
        and w.value_type in (ConsistencyValueType.DATE, ConsistencyValueType.TIME)
        for w in find_consistency_warnings(
            body, prompt.event_info, context_texts=_context_texts(prompt)
        )
    )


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
    やり直しの指示には、日時を Event_Info のとおりに書くよう添える（REQ-03）。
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

        bodies = [apply_fixed_hashtags(body, prompt) for body in output.candidates]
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
    # Event_Info がなければ find_consistency_warnings は空を返す（要件 4.8、12.10）。
    # 警告があっても Candidate は除かない（要件 12.7）。
    warnings = tuple(
        _consistency_warning(w)
        for w in find_consistency_warnings(
            body,
            prompt.event_info,
            url_policy=prompt.include_event_url,
            context_texts=_context_texts(prompt),
        )
    )
    return Candidate(
        candidate_id=new_id(),
        body=body,
        hashtags=extract_hashtags(body),
        length=count_text_length(body, prompt.platform_profile),
        warnings=warnings,
        bullet_reflections=reflections,
    )


_FIELD_LABELS = {
    "starts_at": "開始日時",
    "ends_at": "終了日時",
    "url": "URL",
    "related_urls": "関連 URL",
    "content_instruction": "今回の案内内容",
    "project_context": "プロジェクトの関連 URL",
}
_DATETIME_FIELDS = frozenset({"starts_at", "ends_at"})
_VALUE_TYPE_LABELS = {
    ConsistencyValueType.DATE: "日付",
    ConsistencyValueType.TIME: "時刻",
    ConsistencyValueType.URL: "URL",
}


def _describe_event_value(field: str, value: str) -> str:
    """警告に載せる Event_Info の値。日時は曜日を添えて読みやすくする。"""
    label = _FIELD_LABELS.get(field, field)
    shown = value
    if field in _DATETIME_FIELDS:
        try:
            shown = format_datetime_with_weekday(datetime.fromisoformat(value))
        except ValueError:
            shown = value
    return f"{label}（{shown}）"


def consistency_message(item: ConsistencyWarning) -> str:
    """ConsistencyWarning の内容を、人が読める 1 文にする（REQ-06）。

    本文のどの記述が Event_Info のどの値と食い違うか、または何が記載されていないかを
    具体的な値つきで示す。
    """
    fields = item.event_fields or tuple(item.event_field.split(","))
    values = [
        _describe_event_value(field, value)
        for field, value in zip(fields, item.event_values, strict=False)
    ]
    where = "下書き" if item.target is ConsistencyTarget.DRAFT_MESSAGE else "本文"
    if item.kind is ConsistencyKind.MISMATCH:
        kind_label = _VALUE_TYPE_LABELS.get(item.value_type, "") if item.value_type else ""
        quoted = f"{where}の{kind_label}「{item.matched_text}」"
        if len(values) == 1:
            return f"{quoted}が{values[0]}と一致しません"
        return f"{quoted}が{'、'.join(values)}のどれとも一致しません"
    if len(values) > 1:
        return f"{'、'.join(values)}のいずれも{where}に記載されていません"
    detail = values[0] if values else _FIELD_LABELS.get(item.event_field, item.event_field)
    if item.event_field == "starts_at":
        return f"{detail}の日付も時刻も{where}に記載されていません"
    return f"{detail}が{where}に記載されていません"


def _consistency_warning(item: ConsistencyWarning) -> Warning:
    """ConsistencyWarning を Candidate に付ける Warning に包む。"""
    return Warning(
        kind=WarningKind.CONSISTENCY, message=consistency_message(item), consistency=item
    )
