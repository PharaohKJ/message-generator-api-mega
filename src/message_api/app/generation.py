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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from message_api.app.model_ports import GenerationModel, Prompt
from message_api.domain.consistency import find_consistency_warnings
from message_api.domain.counting import count_text_length
from message_api.domain.dedup import filter_new
from message_api.domain.enums import (
    ConsistencyKind,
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


def extract_hashtags(body: str) -> tuple[str, ...]:
    """本文中のハッシュタグを、本文中の表記のまま、現れる順に取り出す。"""
    return tuple(m.group(0) for m in _HASHTAG_RE.finditer(body))


def default_reflection_judge(body: str, bullet: str) -> bool:
    """既定の反映判定。本文が項目の内容を部分文字列として含めば反映とする。

    限界: 言い換え・要約で盛り込まれた項目（要件 4.7 では反映）は、文字列が一致しないため
    未反映と判定される。精度が必要な場合は、モデルの判定を使う関数を差し替える。
    """
    return bullet.strip() in body


def _classify(
    bodies: Sequence[str],
    prior_bodies: Sequence[str],
    prompt: Prompt,
    hashtag_limit: int,
) -> tuple[list[str], int, int]:
    """本文を後処理し、（残す本文、上限超過で除いた件数、重複で除いた件数）を返す。"""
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
    return [within[i] for i in kept_idx], over, len(removed_idx)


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
    hashtag_limit = min(prompt.style_parameters.hashtag_count, profile.max_hashtags)
    prior = tuple(prompt.previous_bodies if previous_bodies is None else previous_bodies)

    kept: list[str] = []
    total_over = 0
    total_dup = 0
    input_tokens = 0
    output_tokens = 0
    model_id = ""

    needed = n
    for _ in range(MAX_RETRY_ROUNDS + 1):
        call_prompt = replace(
            prompt,
            previous_bodies=prior + tuple(kept),
            candidate_count=needed,
        )
        output = model.generate(call_prompt, needed)
        model_id = output.model_id
        input_tokens += output.input_tokens
        output_tokens += output.output_tokens

        fresh, over, dup = _classify(output.candidates, prior + tuple(kept), prompt, hashtag_limit)
        total_over += over
        total_dup += dup
        kept.extend(fresh[:needed])
        needed = n - len(kept)
        if needed <= 0:
            break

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

    candidates = tuple(_build_candidate(body, prompt, new_id, reflection_judge) for body in kept)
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
) -> Candidate:
    """本文から Candidate を組み立てる（ハッシュタグ、文字数、反映状況、整合性の警告）。"""
    reflections: tuple[BulletReflection, ...] | None = None
    if prompt.generation_mode is GenerationMode.FROM_BULLETS:
        # 項目と同じ件数・同じ順で並べる。番号は先頭を 1 とする（要件 4.3）。
        reflections = tuple(
            BulletReflection(
                index=i,
                status=(
                    ReflectionStatus.REFLECTED
                    if reflection_judge(body, bullet)
                    else ReflectionStatus.NOT_REFLECTED
                ),
            )
            for i, bullet in enumerate(prompt.bullet_points or (), start=1)
        )
    # Event_Info がなければ find_consistency_warnings は空を返す（要件 4.8、12.10）。
    # 警告があっても Candidate は除かない（要件 12.7）。
    warnings = tuple(
        _consistency_warning(w) for w in find_consistency_warnings(body, prompt.event_info)
    )
    return Candidate(
        candidate_id=new_id(),
        body=body,
        hashtags=extract_hashtags(body),
        length=count_text_length(body, prompt.platform_profile),
        warnings=warnings,
        bullet_reflections=reflections,
    )


def _consistency_warning(item: ConsistencyWarning) -> Warning:
    """ConsistencyWarning を Candidate に付ける Warning に包む。"""
    if item.kind is ConsistencyKind.MISMATCH:
        message = "本文の日付・時刻・URL が Event_Info と一致しません"
    else:
        message = "Event_Info の日付・時刻・URL が本文に記載されていません"
    return Warning(kind=WarningKind.CONSISTENCY, message=message, consistency=item)
