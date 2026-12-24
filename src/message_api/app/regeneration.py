"""再生成の入力の組み立て（要件 10.1〜10.4、10.6〜10.9、20.8）。

AWS にも I/O にも依存しない純粋な関数だけを持つ。元の Generation_Job や Candidate は
読むだけで書き換えない（要件 10.9）。新しい Generation_Job の作成、生成モデルの呼び出し、
永続化は別の層が担当する。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from message_api.api.validation import ReferenceInput, RegenerationRequest
from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    ProofreadLevel,
    UrlPolicy,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import (
    Candidate,
    EventInfo,
    GenerationJob,
    ProjectContext,
    ReferenceMessage,
    StyleParameters,
)

# Reference_Input を実際の Reference_Message に解決する関数（本文の取得は呼び出し側が担当する）
ReferenceResolver = Callable[[ReferenceInput], ReferenceMessage]

# 祖先をたどる上限（循環したデータで無限に回らないための安全策）
_MAX_ANCESTOR_DEPTH = 1000


@dataclass(frozen=True)
class RegenerationPlan:
    """再生成で作る新しい Generation_Job の入力。

    ``parent_job_id`` は新しい Generation_Job の親 Job_ID として記録する（要件 10.2）。
    ``additional_instructions`` は古い順の追加指示の一覧で、末尾が今回の追加指示（要件 10.1）。
    ``rewrite_target_body`` は Candidate_ID を指定したときの書き直す対象の本文（要件 10.4）。
    """

    parent_job_id: str
    message_type: MessageType
    generation_mode: GenerationMode
    platform: str
    event_info: EventInfo | None
    bullet_points: tuple[str, ...] | None
    draft_message: str | None
    proofread_level: ProofreadLevel | None
    style_instruction: str | None
    style_preset_id: str | None
    candidate_count: int | None
    style_parameters: StyleParameters
    reference_messages: tuple[ReferenceMessage, ...]
    additional_instructions: tuple[str, ...]
    target_candidate_id: str | None = None
    rewrite_target_body: str | None = None
    include_event_url: UrlPolicy = UrlPolicy.REQUIRED
    content_instruction: str | None = None
    project_context: ProjectContext | None = None
    fixed_hashtags: tuple[str, ...] = ()
    allow_additional_hashtags: bool = False
    reserved_length: int = 0
    hashtag_count_explicit: bool = False


def _not_found() -> ApiError:
    """元の Generation_Job が存在しないものとして扱うエラー（要件 10.6）。"""
    return ApiError(build_error(ErrorCode.NOT_FOUND, "指定された Generation_Job が見つかりません"))


def _instruction_chain(parent: GenerationJob, ancestors: Sequence[GenerationJob]) -> list[str]:
    """親と祖先の追加指示を古い順に集める。ancestors は親に近い順。"""
    chain = [parent, *ancestors]
    instructions = [
        job.input.additional_instruction
        for job in reversed(chain)
        if job.input.additional_instruction
    ]
    return instructions


def build_regeneration_input(
    parent: GenerationJob,
    request: RegenerationRequest,
    *,
    parent_candidates: Sequence[Candidate],
    ancestors: Sequence[GenerationJob] = (),
    resolve_reference: ReferenceResolver | None = None,
) -> RegenerationPlan:
    """元の Generation_Job と再生成のリクエストから、新しい Generation_Job の入力を組み立てる。

    検査の順序は、Owner_ID（404）、元の状態（409）、Candidate_ID（400）。
    ``ancestors`` は元の Generation_Job の祖先で、親に近い順に並べる。
    元が再生成で作られた場合の追加指示の引き継ぎに使う（要件 10.1）。
    ``resolve_reference`` は、リクエストが Reference_Message を指定したときだけ必要で、
    指定された一覧の全体で引き継いだ一覧を置き換える（要件 10.3）。
    """
    # 要件 10.6: Owner_ID が異なる場合は、元の Generation_Job が存在しないものとして扱う
    if request.owner_id != parent.owner_id:
        raise _not_found()

    # 要件 10.7: 元の Generation_Job が succeeded でなければ作らない
    if parent.status is not JobStatus.SUCCEEDED:
        raise ApiError(
            build_error(
                ErrorCode.PARENT_JOB_NOT_SUCCEEDED,
                "元の Generation_Job が成功していないため、再生成できません",
                parent_state=parent.status,
            )
        )

    # 要件 10.4、10.8: Candidate_ID は元の Generation_Job の Candidate でなければならない
    rewrite_target_body: str | None = None
    if request.candidate_id is not None:
        target = next(
            (c for c in parent_candidates if c.candidate_id == request.candidate_id), None
        )
        if target is None:
            raise ApiError(
                build_error(
                    ErrorCode.CANDIDATE_NOT_IN_PARENT_JOB,
                    "指定された Candidate_ID は元の Generation_Job の Candidate ではありません",
                )
            )
        rewrite_target_body = target.body

    # 要件 10.3: 指定された Style_Parameters の項目だけを上書きする
    style = replace(parent.style_parameters, **request.style_overrides.to_mapping())

    # 要件 10.3: Reference_Message は指定があれば一覧の全体を置き換える
    if request.reference_messages is None:
        references = parent.reference_messages
    elif not request.reference_messages:
        references = ()
    elif resolve_reference is None:
        raise ValueError("Reference_Message を指定するときは resolve_reference が必要です")
    else:
        references = tuple(resolve_reference(item) for item in request.reference_messages)

    candidate_count = (
        request.candidate_count
        if request.candidate_count is not None
        else parent.input.candidate_count
    )
    instructions = (
        *_instruction_chain(parent, ancestors),
        request.additional_instruction,
    )

    return RegenerationPlan(
        parent_job_id=parent.job_id,
        message_type=parent.message_type,  # 要件 20.8: Message_Type は元と同じ
        generation_mode=parent.generation_mode,
        platform=parent.platform,
        event_info=parent.input.event_info,
        bullet_points=parent.input.bullet_points,
        draft_message=parent.input.draft_message,
        proofread_level=parent.proofread_level,
        style_instruction=parent.input.style_instruction,
        style_preset_id=parent.input.style_preset_id,
        candidate_count=candidate_count,
        style_parameters=style,
        reference_messages=references,
        additional_instructions=instructions,
        target_candidate_id=request.candidate_id,
        rewrite_target_body=rewrite_target_body,
        include_event_url=UrlPolicy(parent.input.include_event_url or UrlPolicy.REQUIRED),
        content_instruction=parent.input.content_instruction,
        project_context=parent.input.project_context,
        fixed_hashtags=parent.input.fixed_hashtags,
        allow_additional_hashtags=parent.input.allow_additional_hashtags,
        reserved_length=parent.input.reserved_length,
        hashtag_count_explicit=parent.input.hashtag_count_explicit,
    )


def collect_ancestor_job_ids(
    job: GenerationJob,
    get_job: Callable[[str], GenerationJob | None],
) -> tuple[str, ...]:
    """親 Job_ID をさかのぼってたどれる祖先の Job_ID を、親に近い順に集める（要件 11.1）。

    ``get_job`` は Job_ID から Generation_Job を返す（なければ None）。
    取得できない祖先、または循環した系列に当たった時点で打ち切る。
    ``job`` 自身は含めない。
    """
    return tuple(ancestor.job_id for ancestor in collect_ancestors(job, get_job))


def collect_ancestors(
    job: GenerationJob,
    get_job: Callable[[str], GenerationJob | None],
) -> tuple[GenerationJob, ...]:
    """祖先の Generation_Job を親に近い順に集める。``job`` 自身は含めない。"""
    found: list[GenerationJob] = []
    seen = {job.job_id}
    current = job
    while current.parent_job_id is not None and len(found) < _MAX_ANCESTOR_DEPTH:
        if current.parent_job_id in seen:
            break
        parent = get_job(current.parent_job_id)
        if parent is None:
            break
        seen.add(parent.job_id)
        found.append(parent)
        current = parent
    return tuple(found)
