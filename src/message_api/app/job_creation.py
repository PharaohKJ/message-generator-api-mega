"""生成・校正・再生成のユースケース（要件 2〜7、9〜11、15、16、22）。

POST /v1/projects/{project_id}/generation-jobs と、その再生成を、次の順に処理する。

1. Project の確認（なければ 404）と、``event_id`` の確認（なければ 400 reference_not_found）。
2. ``Idempotency-Key`` があれば、判定（``begin``）。再送なら既存の結果・処理中・エラー・衝突を
   返し、新しい試行（PROCEED）のときだけ続ける（要件 15）。ヘッダがなければ判定しない。
3. Platform と Style_Parameters の解決、Reference_Message の解決、比較対象の Candidate の選択。
   ここでの失敗は Generation_Job を作らないので、``Idempotency-Key`` を保持しない（要件 15.9）。
4. 1 日あたりの作成数の予約（``reserve_or_reject``）。上限なら 429 でキーを保持しない（要件 22.6）。
5. Generation_Job を queued で作り、保存してキーに紐付ける。
6. 別スレッドで、Info と Document の読み込み（Context の組み立て）、生成・校正を行い、
   Sync_Timeout まで完了を待つ（要件 16）。

同期の待ち合わせの方式（要件 16.5、16.7、16.8）:
    生成・校正は専用のスレッドで行う。呼び出し側のスレッドは Sync_Timeout まで完了を待つ。
    結果の保存（Candidate と終端の状態）とタイムアウトの記録は同じロックの中で行い、
    先に終端へ進めたほうだけが有効になる。タイムアウトで failed にした後に生成が終わっても、
    ワーカーは何も保存しない。Candidate は Job_ID による取得にも履歴にも現れず、
    状態は failed（timeout）のまま保たれる。呼び出し元の接続が切れても、Lambda の呼び出しは
    最後まで動くので、結果は記録される。

Job_ID の確定（要件 15.8）:
    同時に到着した同じリクエストの待たされた側は、登録直後の記録（Job 未紐付け）を見る。
    この場合は、Job が紐付くまで ``begin`` を呼び直して待つ。待つ間に先行のリクエストが
    記録を解放すれば、待った側が新しい試行を引き受ける。上限まで待っても紐付かなければ、
    503（retryable=true）にして、同じキーでの再送を促す。

Context は、生成のたびに最新の Info と Document から組み立てる（再生成でも、親の時点の内容は
使わない）。Content_Policy の検査は初版では作らないので、ここでは呼ばない（要件 13）。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from message_api.api.dispatcher import ApiResponse, CallerContext
from message_api.api.validation import GenerationRequest, ReferenceInput, RegenerationRequest
from message_api.app.catalog import (
    CatalogSource,
    get_default_style_preset,
    get_style_preset,
)
from message_api.app.comparison import select_comparison_candidates
from message_api.app.context_loader import load_context
from message_api.app.generation import generate_candidates
from message_api.app.model_ports import GenerationModel, ModelOutput, Prompt
from message_api.app.ports import JobRepository, ProjectRepository
from message_api.app.proofreading import proofread_message
from message_api.app.quota_admission import reserve_or_reject
from message_api.app.references import reference_bodies, resolve_references
from message_api.app.regeneration import build_regeneration_input, collect_ancestors
from message_api.domain.api_client import DEFAULT_DAILY_JOB_LIMIT, DEFAULT_RETENTION_DAYS
from message_api.domain.context import summarize_context
from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    ProofreadLevel,
    WarningKind,
)
from message_api.domain.errors import ApiError, build_envelope, build_error
from message_api.domain.idempotency import (
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    IdemDecision,
    IdemOutcome,
    request_fingerprint,
)
from message_api.domain.job_metadata import record_model_usage
from message_api.domain.job_state import create_job, mark_failed, mark_processing, mark_succeeded
from message_api.domain.models import (
    Candidate,
    ContextSummary,
    ErrorBody,
    ErrorItem,
    GenerationJob,
    JobInput,
    PlatformProfile,
    ReferenceMessage,
    Scope,
    StyleParameters,
)
from message_api.domain.models import Warning as WarningItem
from message_api.domain.quota import JST
from message_api.domain.style import resolve_style
from message_api.observability import record_model_usage_metrics

logger = logging.getLogger(__name__)

# Idempotency-Key の記録に残す操作の種類（要件 15.2）。再生成とは別の種類にする。
OPERATION = "create_generation_job"
REGENERATION_OPERATION = "create_regeneration"

# 生成の指示に使ったテンプレートの版（要件 2.9）。指示の内容を変えたときに上げる。
TEMPLATE_VERSION = "sns-post-v2"

# Sync_Timeout の初期値と、運用者が設定できる範囲（要件 16.4）
DEFAULT_SYNC_TIMEOUT_SECONDS = 25.0
SYNC_TIMEOUT_RANGE = (20.0, 60.0)

# 同じリクエストが同時に届いたとき、Job の紐付けを待つ上限と間隔（秒）
DEFAULT_IDEMPOTENCY_WAIT_SECONDS = 10.0
DEFAULT_IDEMPOTENCY_POLL_SECONDS = 0.2

# 候補数の既定（要件 3.6）。検証が補うが、検証を通らずに呼ばれた場合に備える。
DEFAULT_CANDIDATE_COUNT = 3

_TIMEOUT_MESSAGE = "処理が Sync_Timeout 以内に完了しませんでした"
_INTERNAL_MESSAGE = "内部エラーが発生しました"
_WAIT_EXHAUSTED_MESSAGE = "同じ Idempotency-Key の処理を確認できませんでした。再送してください"
_NOT_FOUND_MESSAGE = "指定された Generation_Job は見つかりません。"
_PROJECT_NOT_FOUND_MESSAGE = "指定された Project は見つかりません。"
_CONTEXT_TRUNCATED_MESSAGE = (
    "背景資料が長いため、一部を切り詰めたか、省きました。context に内訳を示します"
)


class IdempotencyPort(Protocol):
    """冪等性の記録（``DynamoIdempotencyStore`` が満たす）。"""

    def begin(
        self,
        client_id: str,
        key: str,
        operation: str,
        request_hash: str,
        *,
        now: datetime,
        is_job_deleted: Callable[[str], bool],
    ) -> IdemDecision: ...

    def attach_job(self, client_id: str, key: str, job_id: str, *, now: datetime) -> None: ...

    def record_result(
        self,
        client_id: str,
        key: str,
        job_id: str,
        status: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        retryable: bool | None = None,
    ) -> None: ...

    def release(self, client_id: str, key: str) -> None: ...


class QuotaPort(Protocol):
    """1 日あたりの作成数のカウンタ（``DynamoQuotaStore`` が満たす）。"""

    def try_reserve(self, client_id: str, limit: int, *, now: datetime) -> object | None: ...

    def release(self, client_id: str, *, now_or_date: datetime | str) -> None: ...


@dataclass(frozen=True)
class JobServiceConfig:
    """ユースケースの設定。"""

    sync_timeout_seconds: float = DEFAULT_SYNC_TIMEOUT_SECONDS
    template_version: str = TEMPLATE_VERSION
    idempotency_wait_seconds: float = DEFAULT_IDEMPOTENCY_WAIT_SECONDS
    idempotency_poll_seconds: float = DEFAULT_IDEMPOTENCY_POLL_SECONDS


def parse_sync_timeout(value: str | None) -> float:
    """環境変数 SYNC_TIMEOUT_SECONDS の値を Sync_Timeout にする。

    未設定なら初期値（25 秒）。20 秒以上 60 秒以下の範囲外と数値でない値は ValueError（要件 16.4）。
    """
    if value is None or value == "":
        return DEFAULT_SYNC_TIMEOUT_SECONDS
    try:
        seconds = float(value)
    except ValueError as error:
        raise ValueError("SYNC_TIMEOUT_SECONDS は数値にしてください") from error
    low, high = SYNC_TIMEOUT_RANGE
    if not low <= seconds <= high:
        raise ValueError(f"SYNC_TIMEOUT_SECONDS は {low:g} 以上 {high:g} 以下にしてください")
    return seconds


class _RecordingModel:
    """モデルの呼び出し回数・トークン・識別子を数える薄い包み。"""

    def __init__(self, inner: GenerationModel) -> None:
        self._inner = inner
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.model_id: str | None = None

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        self.calls += 1
        output = self._inner.generate(prompt, n)
        self.input_tokens += output.input_tokens
        self.output_tokens += output.output_tokens
        self.model_id = output.model_id
        return output


@dataclass(frozen=True)
class _Plan:
    """Generation_Job の作成と生成に必要な、解決済みの値。

    ``prompt_fields`` は、Prompt のうち、Context と今日の日付と Event の日時以外の項目
    （これらは、スレッドの中で Info と Document を読んでから足す）。
    """

    prompt_fields: Mapping[str, Any]
    job_input: JobInput
    references: tuple[ReferenceMessage, ...]
    style_warnings: tuple[WarningItem, ...]
    compared_candidate_ids: tuple[str, ...]
    style_parameters: StyleParameters


@dataclass(frozen=True)
class _Generated:
    """生成・校正を終えた結果。"""

    candidates: tuple[Candidate, ...]
    warnings: tuple[WarningItem, ...]
    model_id: str
    context: ContextSummary


@dataclass(frozen=True)
class _Target:
    """Job の保存と冪等性の記録に必要な項目。"""

    scope: Scope
    project_id: str
    event_id: str | None
    idempotency_key: str | None
    platform: str
    generation_mode: GenerationMode


class _Run:
    """1 回の同期実行の共有状態。結果の確定は ``lock`` の中だけで行う。"""

    def __init__(self, job: GenerationJob) -> None:
        self.job = job  # 最後に保存した Job
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.timed_out = False
        self.response: ApiResponse | None = None
        self.error: ApiError | None = None

    @property
    def settled(self) -> bool:
        return self.response is not None or self.error is not None


def _request_mapping(
    request: GenerationRequest, project_id: str, owner_id: str
) -> Mapping[str, Any]:
    """リクエストの指紋の元。Project と Owner を含め、別の Project への同じキーの再送を衝突にする。

    検証前の本文があればそれを使い、省略値の補完前の内容で比べる。
    """
    body = request.raw_body if request.raw_body is not None else _asdict(request)
    result: Mapping[str, Any] = json.loads(
        json.dumps({"project_id": project_id, "owner_id": owner_id, **body}, default=str)
    )
    return result


def _regeneration_mapping(
    job_id: str, request: RegenerationRequest, project_id: str, owner_id: str
) -> Mapping[str, Any]:
    """再生成の指紋の元。元の Job_ID も含め、別の Job への同じキーの再送を衝突にする。"""
    body = request.raw_body if request.raw_body is not None else _asdict(request)
    result: Mapping[str, Any] = json.loads(
        json.dumps(
            {"project_id": project_id, "owner_id": owner_id, "job_id": job_id, **body},
            default=str,
        )
    )
    return result


def _asdict(request: GenerationRequest | RegenerationRequest) -> dict[str, Any]:
    from dataclasses import asdict

    values = asdict(request)
    values.pop("raw_body", None)
    return values


def _utc_now() -> datetime:
    return datetime.now(UTC)


class GenerationJobService:
    """POST /v1/projects/{project_id}/generation-jobs と再生成のユースケース。"""

    def __init__(
        self,
        repo: JobRepository,
        projects: ProjectRepository,
        catalog: CatalogSource,
        model: GenerationModel,
        idempotency: IdempotencyPort,
        quota: QuotaPort,
        *,
        config: JobServiceConfig | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repo = repo
        self._projects = projects
        self._catalog = catalog
        self._model = model
        self._idem = idempotency
        self._quota = quota
        self._config = config or JobServiceConfig()
        self._clock = clock
        self._sleep = sleep
        self._monotonic = monotonic

    # ---- 入口 ----

    def create(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        idempotency_key: str | None,
        request: GenerationRequest,
    ) -> ApiResponse:
        """生成・校正を依頼し、同期レスポンスを返す。

        Sync_Timeout はこの呼び出しの開始時点から数える。``idempotency_key`` がなければ、
        再送の判定をしない。

        Raises:
            ApiError: Project や Event がない、再送の衝突・削除、入力の解決の失敗、上限超過、
                failed の結果、タイムアウト。
        """
        started = self._monotonic()
        scope = Scope(caller.api_client_id, owner_id)
        self._require_project(scope, project_id)
        self._require_event(scope, project_id, request.event_id)

        if idempotency_key is not None:
            fingerprint = request_fingerprint(
                OPERATION, _request_mapping(request, project_id, owner_id)
            )
            decision = self._begin(scope, project_id, idempotency_key, fingerprint, OPERATION)
            if decision.outcome is not IdemOutcome.PROCEED:
                return self._respond_to_resend(scope, project_id, decision)

        try:
            plan = self._plan(scope, project_id, request)
            target = _Target(
                scope,
                project_id,
                request.event_id,
                idempotency_key,
                request.platform,
                request.generation_mode,
            )
            job = self._admit_plan(
                caller,
                target,
                plan,
                proofread_level=request.proofread_level,
                correlation_id=request.correlation_id,
            )
        except Exception:
            # Job を作らずに終わった。キーを保持しない（要件 15.9）
            self._release_key(scope, idempotency_key)
            raise

        deadline = started + self._config.sync_timeout_seconds
        return self._run_sync(caller, target, job, plan, deadline)

    def regenerate(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        parent_job_id: str,
        idempotency_key: str | None,
        request: RegenerationRequest,
    ) -> ApiResponse:
        """元の Generation_Job に追加の指示を加えて再生成し、同期レスポンスを返す（要件 10）。

        冪等性、1 日あたりの作成数の予約、Sync_Timeout と 504 の扱いは生成と同じ。
        元の Job が存在しない・他の API_Client、Owner、Project のものなら 404、succeeded でなければ
        409、Candidate_ID が元の Candidate でなければ 400 にし、いずれも Job を作らず、
        キーも保持しない。元の Job と Candidate は変更しない（要件 10.9）。

        Raises:
            ApiError: 再送の衝突・削除、元の Job の検査の失敗、上限超過、failed の結果、
                タイムアウト。
        """
        started = self._monotonic()
        scope = Scope(caller.api_client_id, owner_id)
        self._require_project(scope, project_id)

        if idempotency_key is not None:
            fingerprint = request_fingerprint(
                REGENERATION_OPERATION,
                _regeneration_mapping(parent_job_id, request, project_id, owner_id),
            )
            decision = self._begin(
                scope, project_id, idempotency_key, fingerprint, REGENERATION_OPERATION
            )
            if decision.outcome is not IdemOutcome.PROCEED:
                return self._respond_to_resend(scope, project_id, decision)

        try:
            parent = self._repo.get_job(scope, project_id, parent_job_id)
            if parent is None:
                raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))
            plan, parent_target = self._plan_regeneration(scope, project_id, parent, request)
            target = replace(parent_target, idempotency_key=idempotency_key)
            job = self._admit_plan(
                caller,
                target,
                plan,
                proofread_level=parent.proofread_level,
                correlation_id=request.correlation_id,
                parent_job_id=parent.job_id,
            )
        except Exception:
            # Job を作らずに終わった。キーを保持しない（要件 15.9）
            self._release_key(scope, idempotency_key)
            raise

        deadline = started + self._config.sync_timeout_seconds
        return self._run_sync(caller, target, job, plan, deadline)

    # ---- Project と Event の確認 ----

    def _require_project(self, scope: Scope, project_id: str) -> None:
        if self._projects.get_project(scope, project_id) is None:
            raise ApiError(build_error(ErrorCode.NOT_FOUND, _PROJECT_NOT_FOUND_MESSAGE))

    def _require_event(self, scope: Scope, project_id: str, event_id: str | None) -> None:
        """``event_id`` が同じ Project の、削除されていない Event であることを確かめる。"""
        if event_id is None:
            return
        if self._projects.get_event(scope, project_id, event_id) is None:
            raise ApiError(
                build_error(
                    ErrorCode.REFERENCE_NOT_FOUND,
                    "指定された Event が見つかりません",
                    errors=[ErrorItem("event_id", f"Event {event_id} は見つかりません")],
                )
            )

    # ---- 入力の解決 ----

    def _find_platform(self, platform_id: str) -> PlatformProfile:
        platform = next(
            (p for p in self._catalog.platforms() if p.platform_id == platform_id), None
        )
        if platform is None:
            raise ApiError(
                build_error(
                    ErrorCode.UNSUPPORTED_VALUE, f"対応していない Platform です: {platform_id}"
                )
            )
        return platform.profile

    @staticmethod
    def _apply_max_length(profile: PlatformProfile, max_length: int | None) -> PlatformProfile:
        """``max_length`` を、Platform の上限より小さい値として適用する。"""
        if max_length is None:
            return profile
        if max_length >= profile.max_length:
            raise ApiError(
                build_error(
                    ErrorCode.INVALID_REQUEST,
                    "リクエストの内容が不正です",
                    errors=[
                        ErrorItem(
                            "max_length",
                            f"Platform の文字数の上限（{profile.max_length}）より"
                            "小さくなければなりません",
                        )
                    ],
                )
            )
        return replace(profile, max_length=max_length)

    def _plan(self, scope: Scope, project_id: str, request: GenerationRequest) -> _Plan:
        """Platform、Style_Parameters、Reference_Message、比較対象を解決する。"""
        profile = self._apply_max_length(self._find_platform(request.platform), request.max_length)
        max_hashtags = self._find_platform(request.platform).max_hashtags
        preset = (
            get_style_preset(self._catalog, request.style_preset_id)
            if request.style_preset_id
            else None
        )
        resolved = resolve_style(
            preset.parameters if preset else None,
            request.style_overrides.to_mapping(),
            get_default_style_preset(self._catalog).parameters,
            max_hashtags,
        )
        references = resolve_references(
            self._repo, scope, project_id, inputs=request.reference_messages
        )
        explicit = (
            request.style_overrides.hashtag_count is not None or request.style_preset_id is not None
        )
        compared = select_comparison_candidates(
            self._repo,
            scope,
            project_id,
            event_id=request.event_id,
            generation_mode=request.generation_mode,
        )
        job_input = JobInput(
            instruction=request.instruction,
            event_id=request.event_id,
            bullet_points=request.bullet_points,
            draft_message=request.draft_message,
            style_preset_id=request.style_preset_id,
            candidate_count=request.candidate_count,
            max_length=request.max_length,
            hashtag_count_explicit=explicit,
        )
        fields = {
            "generation_mode": request.generation_mode,
            "platform_id": request.platform,
            "platform_profile": profile,
            "style_parameters": resolved.parameters,
            "template_version": self._config.template_version,
            "instruction": request.instruction,
            "bullet_points": request.bullet_points,
            "draft_message": request.draft_message,
            "proofread_level": request.proofread_level,
            "reference_bodies": reference_bodies(references),
            "previous_bodies": tuple(s.candidate.body for s in compared),
            "candidate_count": request.candidate_count or DEFAULT_CANDIDATE_COUNT,
            "hashtag_count_explicit": explicit,
        }
        return _Plan(
            prompt_fields=fields,
            job_input=job_input,
            references=references,
            style_warnings=resolved.warnings,
            compared_candidate_ids=tuple(s.candidate.candidate_id for s in compared),
            style_parameters=resolved.parameters,
        )

    def _plan_regeneration(
        self, scope: Scope, project_id: str, parent: GenerationJob, request: RegenerationRequest
    ) -> tuple[_Plan, _Target]:
        """元の Job から新しい Job の入力を組み立てる。"""
        profile = self._find_platform(parent.platform)
        max_hashtags = profile.max_hashtags
        profile = self._apply_max_length(profile, parent.input.max_length)
        self._require_event(scope, project_id, parent.input.event_id)

        parent_candidates = (
            [
                stored.candidate
                for stored in self._repo.list_job_candidates(
                    scope, project_id, parent.job_id, created_at=parent.created_at
                )
            ]
            if request.candidate_id is not None
            else []
        )
        ancestors = collect_ancestors(
            parent, lambda job_id: self._repo.get_job(scope, project_id, job_id)
        )
        regeneration = build_regeneration_input(
            parent,
            request,
            parent_candidates=parent_candidates,
            ancestors=ancestors,
            resolve_reference=self._reference_resolver(scope, project_id),
        )

        # 新しい Style_Preset があればそれを、なければ元の Job のスタイルを土台にして、
        # 個別の指定で上書きする。個別指定の Hashtag 数が Platform の上限を超えるときは丸める
        # （要件 7.13）
        preset = (
            get_style_preset(self._catalog, request.style_preset_id)
            if request.style_preset_id
            else None
        )
        resolved = resolve_style(
            preset.parameters if preset else parent.style_parameters,
            request.style_overrides.to_mapping(),
            get_default_style_preset(self._catalog).parameters,
            max_hashtags,
        )
        compared = select_comparison_candidates(
            self._repo,
            scope,
            project_id,
            event_id=regeneration.event_id,
            parent_job_ids=(parent.job_id, *(a.job_id for a in ancestors)),
            generation_mode=regeneration.generation_mode,
        )
        job_input = JobInput(
            instruction=regeneration.instruction,
            event_id=regeneration.event_id,
            bullet_points=regeneration.bullet_points,
            draft_message=regeneration.draft_message,
            style_preset_id=regeneration.style_preset_id,
            additional_instruction=request.instruction,
            candidate_count=regeneration.candidate_count,
            target_candidate_id=regeneration.target_candidate_id,
            max_length=regeneration.max_length,
            hashtag_count_explicit=regeneration.hashtag_count_explicit,
        )
        fields = {
            "generation_mode": regeneration.generation_mode,
            "platform_id": parent.platform,
            "platform_profile": profile,
            "style_parameters": resolved.parameters,
            "template_version": self._config.template_version,
            "instruction": regeneration.instruction,
            "additional_instruction": "\n".join(regeneration.additional_instructions) or None,
            "rewrite_target_body": regeneration.rewrite_target_body,
            "bullet_points": regeneration.bullet_points,
            "draft_message": regeneration.draft_message,
            "proofread_level": regeneration.proofread_level,
            "reference_bodies": reference_bodies(regeneration.reference_messages),
            "previous_bodies": tuple(s.candidate.body for s in compared),
            "candidate_count": regeneration.candidate_count or DEFAULT_CANDIDATE_COUNT,
            "hashtag_count_explicit": regeneration.hashtag_count_explicit,
        }
        plan = _Plan(
            prompt_fields=fields,
            job_input=job_input,
            references=regeneration.reference_messages,
            style_warnings=resolved.warnings,
            compared_candidate_ids=tuple(s.candidate.candidate_id for s in compared),
            style_parameters=resolved.parameters,
        )
        target = _Target(
            scope, project_id, regeneration.event_id, None, parent.platform, parent.generation_mode
        )
        return plan, target

    def _reference_resolver(
        self, scope: Scope, project_id: str
    ) -> Callable[[ReferenceInput], ReferenceMessage]:
        """Reference_Input を 1 件ずつ解決する。見つからないときの位置は一覧の添字にそろえる。"""
        position = iter(range(1_000_000))

        def resolve(item: ReferenceInput) -> ReferenceMessage:
            index = next(position)
            try:
                return resolve_references(self._repo, scope, project_id, inputs=[item])[0]
            except ApiError as error:
                body = error.error
                if body.error_code is ErrorCode.REFERENCE_NOT_FOUND:
                    items = [
                        ErrorItem(
                            field=e.field.replace("[0]", f"[{index}]", 1),
                            reason=e.reason,
                        )
                        for e in body.errors
                    ]
                    raise ApiError(
                        build_error(body.error_code, body.message, errors=items)
                    ) from None
                raise

        return resolve

    # ---- 冪等性 ----

    def _begin(
        self, scope: Scope, project_id: str, key: str, fingerprint: str, operation: str
    ) -> IdemDecision:
        """``begin`` を呼ぶ。Job が未紐付けの処理中なら、紐付くまで待って呼び直す。"""

        def is_job_deleted(job_id: str) -> bool:
            return self._repo.get_job(scope, project_id, job_id) is None

        waited = 0.0
        while True:
            decision = self._idem.begin(
                scope.client_id,
                key,
                operation,
                fingerprint,
                now=self._clock(),
                is_job_deleted=is_job_deleted,
            )
            if decision.outcome is not IdemOutcome.IN_PROGRESS or decision.job_id is not None:
                return decision
            if waited >= self._config.idempotency_wait_seconds:
                raise ApiError(build_error(ErrorCode.SERVICE_UNAVAILABLE, _WAIT_EXHAUSTED_MESSAGE))
            self._sleep(self._config.idempotency_poll_seconds)
            waited += self._config.idempotency_poll_seconds

    def _respond_to_resend(
        self, scope: Scope, project_id: str, decision: IdemDecision
    ) -> ApiResponse:
        """再送への応答（要件 15.3〜15.5、15.7、15.11）。"""
        if decision.outcome is IdemOutcome.CONFLICT:
            raise ApiError(
                build_error(
                    ErrorCode.IDEMPOTENCY_KEY_CONFLICT,
                    "同じ Idempotency-Key で、操作の種類またはリクエストの内容が異なります",
                )
            )
        if decision.outcome is IdemOutcome.DELETED or decision.job_id is None:
            raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

        job = self._repo.get_job(scope, project_id, decision.job_id)
        if job is None:
            raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

        # 記録の状態ではなく Job の現在の状態で返す。記録の更新が遅れていても食い違わない。
        if job.status is JobStatus.SUCCEEDED:
            stored = self._repo.list_job_candidates(
                scope, project_id, job.job_id, created_at=job.created_at
            )
            candidates = [s.candidate for s in stored]
            return ApiResponse(200, build_envelope(job, candidates, job.warnings).to_dict())
        if job.status is JobStatus.FAILED:
            raise ApiError(
                job.error
                or build_error(ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=job.job_id)
            )
        # 処理中。完了を待たずに Job_ID と現在の状態を返す（要件 15.5）
        return ApiResponse(202, build_envelope(job).to_dict())

    def _release_key(self, scope: Scope, key: str | None) -> None:
        if key is None:
            return
        try:
            self._idem.release(scope.client_id, key)
        except Exception:
            logger.exception("Idempotency-Key の記録を解放できなかった")

    # ---- Job の作成 ----

    def _admit_plan(
        self,
        caller: CallerContext,
        target: _Target,
        plan: _Plan,
        *,
        proofread_level: ProofreadLevel | None,
        correlation_id: str | None,
        parent_job_id: str | None = None,
    ) -> GenerationJob:
        """1 日あたりの作成数を予約し、Generation_Job を作って保存し、キーに紐付ける。"""
        scope = target.scope
        now = self._clock()

        reservation = reserve_or_reject(
            self._quota,
            self._idem,
            client_id=scope.client_id,
            idempotency_key=target.idempotency_key,
            daily_job_limit=caller.daily_job_limit or DEFAULT_DAILY_JOB_LIMIT,
            now=now,
        )
        job = create_job(
            api_client_id=scope.client_id,
            owner_id=scope.owner_id,
            project_id=target.project_id,
            generation_mode=target.generation_mode,
            platform=target.platform,
            job_input=plan.job_input,
            style_parameters=plan.style_parameters,
            now=now,
            proofread_level=proofread_level,
            reference_messages=plan.references,
            parent_job_id=parent_job_id,
            correlation_id=correlation_id,
        )
        job = replace(
            job,
            compared_candidate_ids=plan.compared_candidate_ids,
            warnings=plan.style_warnings,
        )
        try:
            self._repo.put_job(scope, job, ttl_days=caller.retention_days or DEFAULT_RETENTION_DAYS)
        except Exception:
            # Job を作れなかったので、予約した作成数を戻す（要件 22.5 は作成した Job が対象）
            self._release_quota(scope.client_id, reservation, now)
            raise
        if target.idempotency_key is not None:
            self._idem.attach_job(scope.client_id, target.idempotency_key, job.job_id, now=now)
        return job

    def _release_quota(self, client_id: str, reservation: object, now: datetime) -> None:
        date = getattr(reservation, "date", None)
        try:
            self._quota.release(client_id, now_or_date=date if isinstance(date, str) else now)
        except Exception:
            logger.exception("作成数の予約を戻せなかった")

    # ---- 同期の実行 ----

    def _run_sync(
        self,
        caller: CallerContext,
        target: _Target,
        job: GenerationJob,
        plan: _Plan,
        deadline: float,
    ) -> ApiResponse:
        """生成・校正をスレッドで走らせ、Sync_Timeout まで待つ。"""
        run = _Run(job)
        worker = threading.Thread(
            target=self._work,
            args=(run, caller, target, plan),
            name=f"generation-{job.job_id}",
            daemon=True,
        )
        worker.start()

        if not run.done.wait(timeout=max(deadline - self._monotonic(), 0.0)):
            with run.lock:
                # ロックを待つ間にワーカーが結果を確定していれば、そちらを使う
                if not run.settled:
                    run.timed_out = True
                    self._settle_timeout(run, caller, target)

        if run.response is not None:
            return run.response
        if run.error is not None:
            raise run.error
        raise ApiError(build_error(ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=job.job_id))

    def _work(self, run: _Run, caller: CallerContext, target: _Target, plan: _Plan) -> None:
        """ワーカースレッドの本体。結果の確定はロックの中で、タイムアウト済みなら捨てる。"""
        recorder = _RecordingModel(self._model)
        try:
            if not self._start_processing(run, caller, target):
                return
            generated = self._generate(recorder, target, plan)
            with run.lock:
                if run.timed_out:
                    return  # Sync_Timeout を過ぎて failed にした。結果は保存しない（要件 16.7）
                self._settle_success(run, caller, target, generated)
        except ApiError as error:
            self._settle_failure(run, caller, target, error.error, recorder, error)
        except Exception:
            logger.exception("生成の処理で予期しない例外が発生した")
            internal = build_error(
                ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=run.job.job_id
            )
            self._settle_failure(run, caller, target, internal, recorder, None)
        finally:
            self._emit_model_metrics(recorder, caller)
            run.done.set()

    def _start_processing(self, run: _Run, caller: CallerContext, target: _Target) -> bool:
        """queued を processing にして保存する。タイムアウト済みなら False。"""
        with run.lock:
            if run.timed_out:
                return False
            job = mark_processing(run.job, now=self._clock())
            self._save_job(caller, target, job)
            run.job = job
            return True

    def _generate(self, model: _RecordingModel, target: _Target, plan: _Plan) -> _Generated:
        """Context を組み立て、生成または校正を行い、後処理を終えた結果を返す。"""
        sources, assembled = load_context(
            self._projects,
            target.scope,
            target.project_id,
            target.event_id,
            output_language=plan.style_parameters.output_language,
        )
        event = sources.event
        prompt = Prompt(
            **plan.prompt_fields,
            context=assembled,
            today=self._clock().astimezone(JST).date(),
            event_range=(None, None) if event is None else (event.starts_at, event.ends_at),
        )
        summary = summarize_context(assembled)
        context_warnings: tuple[WarningItem, ...] = ()
        if summary.truncated:
            context_warnings = (
                WarningItem(
                    kind=WarningKind.CONTEXT_TRUNCATED,
                    message=_CONTEXT_TRUNCATED_MESSAGE,
                    details=summary.to_dict(),
                ),
            )
        if prompt.generation_mode is GenerationMode.PROOFREAD:
            proofread = proofread_message(model, prompt)
            return _Generated(
                candidates=(proofread.candidate,),
                warnings=plan.style_warnings + proofread.warnings + context_warnings,
                model_id=proofread.model_id,
                context=summary,
            )
        generated = generate_candidates(model, prompt, prompt.candidate_count)
        return _Generated(
            candidates=generated.candidates,
            warnings=plan.style_warnings + generated.warnings + context_warnings,
            model_id=generated.model_id,
            context=summary,
        )

    def _save_job(self, caller: CallerContext, target: _Target, job: GenerationJob) -> None:
        self._repo.put_job(
            target.scope, job, ttl_days=caller.retention_days or DEFAULT_RETENTION_DAYS
        )

    def _settle_success(
        self, run: _Run, caller: CallerContext, target: _Target, generated: _Generated
    ) -> None:
        """Candidate を保存して succeeded にする。``run.lock`` を持って呼ぶ。"""
        now = self._clock()
        job = record_model_usage(
            run.job,
            model_id=generated.model_id,
            template_version=self._config.template_version,
            now=now,
        )
        job = replace(job, warnings=generated.warnings, context=generated.context)
        ttl_days = caller.retention_days or DEFAULT_RETENTION_DAYS
        # Candidate を 1 件ずつ、1 マイクロ秒ずつずらした作成日時で保存する。
        # 同じ日時だと SK の並びが Candidate_ID の乱数部分で決まり、返した順序が取得のたびに
        # 変わりうる（要件 2.11 は同じ順序を求める）。Job の Candidate の取得
        # （list_job_candidates の created_at）は、Job の作成日時から 1 秒の幅だけを読むので、
        # ずらし方を変えるときは、その幅に収まるようにする。
        for offset, candidate in enumerate(generated.candidates):
            self._repo.put_candidates(
                target.scope,
                target.project_id,
                job.job_id,
                [candidate],
                event_id=target.event_id,
                platform=target.platform,
                generation_mode=target.generation_mode,
                created_at=job.created_at + timedelta(microseconds=offset),
                ttl_days=ttl_days,
            )
        succeeded = mark_succeeded(job, now=now)
        self._save_job(caller, target, succeeded)
        run.job = succeeded
        self._record_key(
            target, succeeded.job_id, STATUS_SUCCEEDED, http_status=200, retryable=None
        )
        run.response = ApiResponse(
            200, build_envelope(succeeded, generated.candidates, succeeded.warnings).to_dict()
        )

    def _settle_failure(
        self,
        run: _Run,
        caller: CallerContext,
        target: _Target,
        error: ErrorBody,
        recorder: _RecordingModel,
        original: ApiError | None,
    ) -> None:
        """Job を failed にして保存し、同期レスポンスのエラーを確定する。"""
        with run.lock:
            if run.timed_out or run.settled:
                return
            failed_error = replace(error, job_id=run.job.job_id)
            try:
                job = run.job
                if recorder.model_id:
                    job = record_model_usage(
                        job,
                        model_id=recorder.model_id,
                        template_version=self._config.template_version,
                        now=self._clock(),
                    )
                failed = mark_failed(job, now=self._clock(), error=failed_error)
                self._save_job(caller, target, failed)
                run.job = failed
                self._record_key(
                    target,
                    failed.job_id,
                    STATUS_FAILED,
                    http_status=_status_of(failed_error),
                    error_code=failed_error.error_code.value,
                    retryable=failed_error.retryable,
                )
            except Exception:
                logger.exception("failed の Generation_Job を保存できなかった")
            run.error = ApiError(
                failed_error,
                retry_after=original.retry_after if original else None,
                quota_reset_at=original.quota_reset_at if original else None,
            )

    def _settle_timeout(self, run: _Run, caller: CallerContext, target: _Target) -> None:
        """Sync_Timeout を過ぎた Job を failed（timeout）にする。``run.lock`` を持って呼ぶ。"""
        error = build_error(ErrorCode.TIMEOUT, _TIMEOUT_MESSAGE, job_id=run.job.job_id)
        try:
            failed = mark_failed(run.job, now=self._clock(), error=error)
            self._save_job(caller, target, failed)
            run.job = failed
            self._record_key(
                target,
                failed.job_id,
                STATUS_FAILED,
                http_status=_status_of(error),
                error_code=error.error_code.value,
                retryable=error.retryable,
            )
        except Exception:
            # 保存できなくても 504 は返す。残った Job は停滞 Job の回収ワーカーが failed にする。
            logger.exception("タイムアウトの Generation_Job を保存できなかった")
        run.error = ApiError(error)

    def _record_key(
        self,
        target: _Target,
        job_id: str,
        status: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        """Idempotency-Key の記録に最終の状態を残す。キーがなければ何もしない。

        記録に失敗しても応答は変えない。
        """
        if target.idempotency_key is None:
            return
        try:
            self._idem.record_result(
                target.scope.client_id,
                target.idempotency_key,
                job_id,
                status,
                http_status=http_status,
                error_code=error_code,
                retryable=retryable,
            )
        except Exception:
            # 記録の更新が遅れても、再送は Job の現在の状態で応答する
            logger.warning("Idempotency-Key の記録に結果を残せなかった")

    @staticmethod
    def _emit_model_metrics(recorder: _RecordingModel, caller: CallerContext) -> None:
        """モデルを呼んだときだけ、呼び出し回数とトークン量のメトリクスを出す（要件 23.4）。"""
        if recorder.calls == 0:
            return
        try:
            record_model_usage_metrics(
                input_tokens=recorder.input_tokens,
                output_tokens=recorder.output_tokens,
                api_client_id=caller.api_client_id,
                invocations=recorder.calls,
            )
        except Exception:
            logger.warning("モデル呼び出しのメトリクスを出せなかった")


def _status_of(error: ErrorBody) -> int:
    """エラーに対応する HTTP ステータス（冪等性の記録に残す）。"""
    return ApiError(error).http_status
