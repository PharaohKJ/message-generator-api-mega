"""生成・校正の依頼（POST /v1/generation-jobs）のユースケース（要件 2〜7、9、11、15、16、22）。

1 回の依頼を、次の順に処理する。

1. Idempotency_Key の判定（``begin``）。再送なら既存の結果・処理中・エラー・衝突を返し、
   新しい試行（PROCEED）のときだけ続ける（要件 15）。
2. Platform と Style_Parameters の解決、Reference_Message の解決、比較対象の Candidate の選択。
   ここでの失敗は Generation_Job を作らないので、Idempotency_Key を保持しない（要件 15.9）。
3. 1 日あたりの作成数の予約（``reserve_or_reject``）。上限なら 429 でキーを保持しない（要件 22.6）。
4. Generation_Job を queued で作り、保存して Idempotency_Key に紐付ける。
5. 別スレッドで生成・校正を行い、Sync_Timeout まで完了を待つ（要件 16）。

同期の待ち合わせの方式（要件 16.5、16.7、16.8）:
    生成・校正は専用のスレッドで行う。呼び出し側のスレッドは Sync_Timeout まで完了を待つ。
    結果の保存（Candidate と終端の状態）とタイムアウトの記録は同じロックの中で行い、
    先に終端へ進めたほうだけが有効になる。タイムアウトで failed にした後に生成が終わっても、
    ワーカーは何も保存しない。Candidate は Job_ID による取得にも Message_History にも現れず、
    状態は failed（timeout）のまま保たれる。呼び出し元の接続が切れても、Lambda の呼び出しは
    最後まで動くので、結果は記録される。

Job_ID の確定（要件 15.8）:
    同時に到着した同じリクエストの待たされた側は、登録直後の記録（Job 未紐付け）を見る。
    この場合は、Job が紐付くまで ``begin`` を呼び直して待つ。待つ間に先行のリクエストが
    記録を解放すれば、待った側が新しい試行を引き受ける。上限まで待っても紐付かなければ、
    503（retryable=true）にして、同じキーでの再送を促す。

Content_Policy の検査は初版では作らないので、ここでは呼ばない（要件 13）。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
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
from message_api.app.generation import generate_candidates
from message_api.app.model_ports import GenerationModel, ModelOutput, Prompt
from message_api.app.ports import JobRepository
from message_api.app.proofreading import proofread_message
from message_api.app.quota_admission import reserve_or_reject
from message_api.app.references import reference_bodies, resolve_references
from message_api.app.regeneration import build_regeneration_input, collect_ancestors
from message_api.domain.api_client import DEFAULT_DAILY_JOB_LIMIT, DEFAULT_RETENTION_DAYS
from message_api.domain.enums import (
    DeliveryMode,
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    ProofreadLevel,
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
    ErrorBody,
    ErrorItem,
    GenerationJob,
    JobInput,
    PlatformProfile,
    ReferenceMessage,
)
from message_api.domain.models import Warning as WarningItem
from message_api.domain.style import resolve_style
from message_api.observability import record_model_usage_metrics

logger = logging.getLogger(__name__)

# Idempotency_Key の記録に残す操作の種類（要件 15.2）。再生成とは別の種類にする。
OPERATION = "create_generation_job"
REGENERATION_OPERATION = "create_regeneration"

# 生成の指示に使ったテンプレートの版（要件 2.9）。指示の内容を変えたときに上げる。
TEMPLATE_VERSION = "sns-post-v1"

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
_WAIT_EXHAUSTED_MESSAGE = "同じ Idempotency_Key の処理を確認できませんでした。再送してください"
_NOT_FOUND_MESSAGE = "指定された Generation_Job は見つかりません。"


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


def effective_profile(
    profile: PlatformProfile, fixed_hashtags: tuple[str, ...], reserved_length: int
) -> PlatformProfile:
    """生成に使う Platform_Profile を返す（REQ-02）。

    ``reserved_length`` は、呼び出し側が後から本文に足す分の文字数。上限から引いた値を
    max_length とする。引くと 1 文字も残らない、または固定ハッシュタグの数が Platform の
    ハッシュタグ数の上限を超えるときは invalid_request にする。
    """
    items: list[ErrorItem] = []
    if reserved_length and reserved_length >= profile.max_length:
        items.append(
            ErrorItem(
                "reserved_length",
                f"Platform の文字数の上限（{profile.max_length}）より小さくなければなりません",
            )
        )
    if len(fixed_hashtags) > profile.max_hashtags:
        items.append(
            ErrorItem(
                "fixed_hashtags",
                f"Platform のハッシュタグ数の上限（{profile.max_hashtags}）以下にしてください",
            )
        )
    if items:
        raise ApiError(
            build_error(ErrorCode.INVALID_REQUEST, "リクエストの内容が不正です", errors=items)
        )
    if not reserved_length:
        return profile
    return replace(profile, max_length=profile.max_length - reserved_length)


@dataclass(frozen=True)
class _Plan:
    """Generation_Job の作成と生成に必要な、解決済みの値。"""

    prompt: Prompt
    job_input: JobInput
    references: tuple[ReferenceMessage, ...]
    style_warnings: tuple[WarningItem, ...]
    compared_candidate_ids: tuple[str, ...]
    event_ref: str | None


@dataclass(frozen=True)
class _Generated:
    """生成・校正を終えた結果。"""

    candidates: tuple[Candidate, ...]
    warnings: tuple[WarningItem, ...]
    model_id: str


class _JobTarget(Protocol):
    """生成・再生成に共通の、Job の保存と冪等性の記録に必要な項目。"""

    @property
    def owner_id(self) -> str: ...

    @property
    def idempotency_key(self) -> str: ...

    @property
    def platform(self) -> str: ...


@dataclass(frozen=True)
class _RegenerationTarget:
    """再生成の保存先（Owner_ID、Idempotency_Key、元の Job の Platform）。"""

    owner_id: str
    idempotency_key: str
    platform: str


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


def _request_mapping(request: GenerationRequest) -> Mapping[str, Any]:
    """検証前の本文がないときの代わりに、リクエストの値から指紋の元を作る。"""
    values = asdict(request)
    values.pop("raw_body", None)
    result: Mapping[str, Any] = json.loads(json.dumps(values, default=str, sort_keys=True))
    return result


def _regeneration_mapping(job_id: str, request: RegenerationRequest) -> Mapping[str, Any]:
    """再生成の指紋の元。元の Job_ID も含め、別の Job への同じキーの再送を衝突にする。"""
    values = asdict(request)
    values["job_id"] = job_id
    result: Mapping[str, Any] = json.loads(json.dumps(values, default=str, sort_keys=True))
    return result


def _utc_now() -> datetime:
    return datetime.now(UTC)


class GenerationJobService:
    """POST /v1/generation-jobs のユースケース。"""

    def __init__(
        self,
        repo: JobRepository,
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
        self._catalog = catalog
        self._model = model
        self._idem = idempotency
        self._quota = quota
        self._config = config or JobServiceConfig()
        self._clock = clock
        self._sleep = sleep
        self._monotonic = monotonic

    # ---- 入口 ----

    def create(self, caller: CallerContext, request: GenerationRequest) -> ApiResponse:
        """生成・校正を依頼し、同期レスポンスを返す。

        Sync_Timeout はこの呼び出しの開始時点から数える。

        Raises:
            ApiError: 再送の衝突・削除、入力の解決の失敗、上限超過、failed の結果、タイムアウト。
        """
        started = self._monotonic()
        client_id = caller.api_client_id
        if request.delivery_mode is not DeliveryMode.SYNC:
            raise ApiError(
                build_error(
                    ErrorCode.UNSUPPORTED_DELIVERY_MODE, "対応していない Delivery_Mode です"
                )
            )

        raw = request.raw_body if request.raw_body is not None else _request_mapping(request)
        fingerprint = request_fingerprint(OPERATION, raw)
        decision = self._begin(caller, request.idempotency_key, fingerprint)
        if decision.outcome is not IdemOutcome.PROCEED:
            return self._respond_to_resend(caller, decision)

        try:
            job, plan = self._admit(caller, request)
        except Exception:
            # Job を作らずに終わった。キーを保持しない（要件 15.9）
            self._release_key(client_id, request.idempotency_key)
            raise

        deadline = started + self._config.sync_timeout_seconds
        return self._run_sync(caller, request, job, plan, deadline)

    def regenerate(
        self, caller: CallerContext, parent_job_id: str, request: RegenerationRequest
    ) -> ApiResponse:
        """元の Generation_Job に追加指示を加えて再生成し、同期レスポンスを返す（要件 10）。

        冪等性、1 日あたりの作成数の予約、Sync_Timeout と 504 の扱いは生成と同じ。
        元の Job が存在しない・他の API_Client や Owner_ID のものなら 404、succeeded でなければ
        409、Candidate_ID が元の Candidate でなければ 400 にし、いずれも Job を作らず、
        Idempotency_Key も保持しない。元の Job と Candidate は変更しない（要件 10.9）。

        Raises:
            ApiError: 再送の衝突・削除、元の Job の検査の失敗、上限超過、failed の結果、
                タイムアウト。
        """
        started = self._monotonic()
        client_id = caller.api_client_id
        if request.delivery_mode is not DeliveryMode.SYNC:
            raise ApiError(
                build_error(
                    ErrorCode.UNSUPPORTED_DELIVERY_MODE, "対応していない Delivery_Mode です"
                )
            )

        fingerprint = request_fingerprint(
            REGENERATION_OPERATION, _regeneration_mapping(parent_job_id, request)
        )
        decision = self._begin(caller, request.idempotency_key, fingerprint, REGENERATION_OPERATION)
        if decision.outcome is not IdemOutcome.PROCEED:
            return self._respond_to_resend(caller, decision)

        try:
            parent = self._repo.get_job(parent_job_id, client_id)
            if parent is None:
                raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))
            plan, target = self._plan_regeneration(caller, parent, request)
            job = self._admit_plan(
                caller,
                plan,
                owner_id=request.owner_id,
                idempotency_key=request.idempotency_key,
                message_type=parent.message_type,
                generation_mode=parent.generation_mode,
                platform=parent.platform,
                delivery_mode=request.delivery_mode,
                proofread_level=parent.proofread_level,
                correlation_id=request.correlation_id,
                parent_job_id=parent.job_id,
            )
        except Exception:
            # Job を作らずに終わった。キーを保持しない（要件 15.9）
            self._release_key(client_id, request.idempotency_key)
            raise

        deadline = started + self._config.sync_timeout_seconds
        return self._run_sync(caller, target, job, plan, deadline)

    def _plan_regeneration(
        self, caller: CallerContext, parent: GenerationJob, request: RegenerationRequest
    ) -> tuple[_Plan, _RegenerationTarget]:
        """元の Job から新しい Job の入力を組み立て、Prompt を作る。"""
        client_id = caller.api_client_id
        platform = next(
            (p for p in self._catalog.platforms() if p.platform_id == parent.platform), None
        )
        if platform is None:
            raise ApiError(
                build_error(
                    ErrorCode.UNSUPPORTED_VALUE, f"対応していない Platform です: {parent.platform}"
                )
            )

        # 他の Owner_ID の Job は、Candidate を読む前に 404 にする（要件 10.6）
        parent_candidates = (
            [
                stored.candidate
                for stored in self._repo.list_job_candidates(
                    client_id, parent.owner_id, parent.job_id
                )
            ]
            if request.candidate_id is not None and request.owner_id == parent.owner_id
            else []
        )
        ancestors = collect_ancestors(parent, lambda jid: self._repo.get_job(jid, client_id))
        regeneration = build_regeneration_input(
            parent,
            request,
            parent_candidates=parent_candidates,
            ancestors=ancestors,
            resolve_reference=self._reference_resolver(client_id, request.owner_id),
        )

        # 個別指定の Hashtag 数が Platform の上限を超えるときは丸める（要件 7.13）
        resolved = resolve_style(
            None,
            asdict(regeneration.style_parameters),
            get_default_style_preset(self._catalog).parameters,
            platform.profile.max_hashtags,
        )

        hashtag_count_explicit = (
            regeneration.hashtag_count_explicit or request.style_overrides.hashtag_count is not None
        )
        event_ref = regeneration.event_info.event_ref if regeneration.event_info else None
        compared = select_comparison_candidates(
            self._repo,
            client_id=client_id,
            owner_id=request.owner_id,
            parent_job_ids=(parent.job_id, *(a.job_id for a in ancestors)),
            event_ref=event_ref,
            generation_mode=regeneration.generation_mode,
        )
        job_input = JobInput(
            event_info=regeneration.event_info,
            bullet_points=regeneration.bullet_points,
            draft_message=regeneration.draft_message,
            style_preset_id=regeneration.style_preset_id,
            style_instruction=regeneration.style_instruction,
            additional_instruction=request.additional_instruction,
            candidate_count=regeneration.candidate_count,
            target_candidate_id=regeneration.target_candidate_id,
            include_event_url=regeneration.include_event_url.value,
            content_instruction=regeneration.content_instruction,
            project_context=regeneration.project_context,
            fixed_hashtags=regeneration.fixed_hashtags,
            allow_additional_hashtags=regeneration.allow_additional_hashtags,
            reserved_length=regeneration.reserved_length,
            hashtag_count_explicit=hashtag_count_explicit,
        )
        prompt = Prompt(
            generation_mode=regeneration.generation_mode,
            platform_id=platform.platform_id,
            platform_profile=effective_profile(
                platform.profile, regeneration.fixed_hashtags, regeneration.reserved_length
            ),
            style_parameters=resolved.parameters,
            template_version=self._config.template_version,
            style_instruction=regeneration.style_instruction,
            additional_instruction="\n".join(regeneration.additional_instructions),
            rewrite_target_body=regeneration.rewrite_target_body,
            event_info=regeneration.event_info,
            bullet_points=regeneration.bullet_points,
            draft_message=regeneration.draft_message,
            proofread_level=regeneration.proofread_level,
            reference_bodies=reference_bodies(regeneration.reference_messages),
            previous_bodies=tuple(s.candidate.body for s in compared),
            candidate_count=regeneration.candidate_count or DEFAULT_CANDIDATE_COUNT,
            include_event_url=regeneration.include_event_url,
            content_instruction=regeneration.content_instruction,
            project_context=regeneration.project_context,
            fixed_hashtags=regeneration.fixed_hashtags,
            allow_additional_hashtags=regeneration.allow_additional_hashtags,
            hashtag_count_explicit=hashtag_count_explicit,
        )
        plan = _Plan(
            prompt=prompt,
            job_input=job_input,
            references=regeneration.reference_messages,
            style_warnings=resolved.warnings,
            compared_candidate_ids=tuple(s.candidate.candidate_id for s in compared),
            event_ref=event_ref,
        )
        target = _RegenerationTarget(
            owner_id=request.owner_id,
            idempotency_key=request.idempotency_key,
            platform=parent.platform,
        )
        return plan, target

    def _reference_resolver(
        self, client_id: str, owner_id: str
    ) -> Callable[[ReferenceInput], ReferenceMessage]:
        """Reference_Input を 1 件ずつ解決する。見つからないときの位置は一覧の添字にそろえる。"""
        position = iter(range(1_000_000))

        def resolve(item: ReferenceInput) -> ReferenceMessage:
            index = next(position)
            try:
                return resolve_references(
                    self._repo, client_id=client_id, owner_id=owner_id, inputs=[item]
                )[0]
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
        self,
        caller: CallerContext,
        key: str,
        fingerprint: str,
        operation: str = OPERATION,
    ) -> IdemDecision:
        """``begin`` を呼ぶ。Job が未紐付けの処理中なら、紐付くまで待って呼び直す。"""
        client_id = caller.api_client_id

        def is_job_deleted(job_id: str) -> bool:
            return self._repo.get_job(job_id, client_id) is None

        waited = 0.0
        while True:
            decision = self._idem.begin(
                client_id,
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

    def _respond_to_resend(self, caller: CallerContext, decision: IdemDecision) -> ApiResponse:
        """再送への応答（要件 15.3〜15.5、15.7、15.11）。"""
        if decision.outcome is IdemOutcome.CONFLICT:
            raise ApiError(
                build_error(
                    ErrorCode.IDEMPOTENCY_KEY_CONFLICT,
                    "同じ Idempotency_Key で、操作の種類またはリクエスト本文が異なります",
                )
            )
        if decision.outcome is IdemOutcome.DELETED or decision.job_id is None:
            raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

        job = self._repo.get_job(decision.job_id, caller.api_client_id)
        if job is None:
            raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

        # 記録の状態ではなく Job の現在の状態で返す。記録の更新が遅れていても食い違わない。
        if job.status is JobStatus.SUCCEEDED:
            stored = self._repo.list_job_candidates(caller.api_client_id, job.owner_id, job.job_id)
            candidates = [s.candidate for s in stored]
            return ApiResponse(200, build_envelope(job, candidates, job.warnings).to_dict())
        if job.status is JobStatus.FAILED:
            raise ApiError(
                job.error
                or build_error(ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=job.job_id)
            )
        # 処理中。完了を待たずに Job_ID と現在の状態を返す（要件 15.5）
        return ApiResponse(202, build_envelope(job).to_dict())

    def _release_key(self, client_id: str, key: str) -> None:
        try:
            self._idem.release(client_id, key)
        except Exception:
            logger.exception("Idempotency_Key の記録を解放できなかった")

    # ---- 入力の解決と Job の作成 ----

    def _admit(
        self, caller: CallerContext, request: GenerationRequest
    ) -> tuple[GenerationJob, _Plan]:
        """入力を解決し、上限を予約して、Generation_Job を作って保存する。"""
        plan = self._plan(caller, request)
        job = self._admit_plan(
            caller,
            plan,
            owner_id=request.owner_id,
            idempotency_key=request.idempotency_key,
            message_type=request.message_type,
            generation_mode=request.generation_mode,
            platform=request.platform,
            delivery_mode=request.delivery_mode,
            proofread_level=request.proofread_level,
            correlation_id=request.correlation_id,
        )
        return job, plan

    def _admit_plan(
        self,
        caller: CallerContext,
        plan: _Plan,
        *,
        owner_id: str,
        idempotency_key: str,
        message_type: MessageType,
        generation_mode: GenerationMode,
        platform: str,
        delivery_mode: DeliveryMode,
        proofread_level: ProofreadLevel | None,
        correlation_id: str | None,
        parent_job_id: str | None = None,
    ) -> GenerationJob:
        """1 日あたりの作成数を予約し、Generation_Job を作って保存し、キーに紐付ける。"""
        client_id = caller.api_client_id
        now = self._clock()

        reservation = reserve_or_reject(
            self._quota,
            self._idem,
            client_id=client_id,
            idempotency_key=idempotency_key,
            daily_job_limit=caller.daily_job_limit or DEFAULT_DAILY_JOB_LIMIT,
            now=now,
        )
        job = create_job(
            api_client_id=client_id,
            owner_id=owner_id,
            message_type=message_type,
            generation_mode=generation_mode,
            platform=platform,
            job_input=plan.job_input,
            style_parameters=plan.prompt.style_parameters,
            now=now,
            delivery_mode=delivery_mode,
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
            self._repo.put_job(
                client_id,
                owner_id,
                job,
                ttl_days=caller.retention_days or DEFAULT_RETENTION_DAYS,
            )
        except Exception:
            # Job を作れなかったので、予約した作成数を戻す（要件 22.5 は作成した Job が対象）
            self._release_quota(client_id, reservation, now)
            raise
        self._idem.attach_job(client_id, idempotency_key, job.job_id, now=now)
        return job

    def _release_quota(self, client_id: str, reservation: object, now: datetime) -> None:
        date = getattr(reservation, "date", None)
        try:
            self._quota.release(client_id, now_or_date=date if isinstance(date, str) else now)
        except Exception:
            logger.exception("作成数の予約を戻せなかった")

    def _plan(self, caller: CallerContext, request: GenerationRequest) -> _Plan:
        """Platform、Style_Parameters、Reference_Message、比較対象を解決して Prompt を作る。"""
        client_id = caller.api_client_id
        platform = next(
            (p for p in self._catalog.platforms() if p.platform_id == request.platform), None
        )
        if platform is None:
            raise ApiError(
                build_error(
                    ErrorCode.UNSUPPORTED_VALUE, f"対応していない Platform です: {request.platform}"
                )
            )

        preset = (
            get_style_preset(self._catalog, request.style_preset_id)
            if request.style_preset_id
            else None
        )
        resolved = resolve_style(
            preset.parameters if preset else None,
            request.style_overrides.to_mapping(),
            get_default_style_preset(self._catalog).parameters,
            platform.profile.max_hashtags,
        )
        references = resolve_references(
            self._repo,
            client_id=client_id,
            owner_id=request.owner_id,
            inputs=request.reference_messages,
        )

        hashtag_count_explicit = (
            request.style_overrides.hashtag_count is not None or request.style_preset_id is not None
        )
        event_ref = request.event_info.event_ref if request.event_info else None
        compared = select_comparison_candidates(
            self._repo,
            client_id=client_id,
            owner_id=request.owner_id,
            event_ref=event_ref,
            generation_mode=request.generation_mode,
        )

        job_input = JobInput(
            event_info=request.event_info,
            bullet_points=request.bullet_points,
            draft_message=request.draft_message,
            style_preset_id=request.style_preset_id,
            style_instruction=request.style_instruction,
            candidate_count=request.candidate_count,
            include_event_url=request.include_event_url.value,
            content_instruction=request.content_instruction,
            project_context=request.project_context,
            fixed_hashtags=request.fixed_hashtags,
            allow_additional_hashtags=request.allow_additional_hashtags,
            reserved_length=request.reserved_length,
            hashtag_count_explicit=hashtag_count_explicit,
        )
        count = request.candidate_count or DEFAULT_CANDIDATE_COUNT
        prompt = Prompt(
            generation_mode=request.generation_mode,
            platform_id=platform.platform_id,
            platform_profile=effective_profile(
                platform.profile, request.fixed_hashtags, request.reserved_length
            ),
            style_parameters=resolved.parameters,
            template_version=self._config.template_version,
            style_instruction=request.style_instruction,
            event_info=request.event_info,
            bullet_points=request.bullet_points,
            draft_message=request.draft_message,
            proofread_level=request.proofread_level,
            reference_bodies=reference_bodies(references),
            previous_bodies=tuple(s.candidate.body for s in compared),
            candidate_count=count,
            include_event_url=request.include_event_url,
            content_instruction=request.content_instruction,
            project_context=request.project_context,
            fixed_hashtags=request.fixed_hashtags,
            allow_additional_hashtags=request.allow_additional_hashtags,
            hashtag_count_explicit=hashtag_count_explicit,
        )
        return _Plan(
            prompt=prompt,
            job_input=job_input,
            references=references,
            style_warnings=resolved.warnings,
            compared_candidate_ids=tuple(s.candidate.candidate_id for s in compared),
            event_ref=event_ref,
        )

    # ---- 同期の実行 ----

    def _run_sync(
        self,
        caller: CallerContext,
        request: _JobTarget,
        job: GenerationJob,
        plan: _Plan,
        deadline: float,
    ) -> ApiResponse:
        """生成・校正をスレッドで走らせ、Sync_Timeout まで待つ。"""
        run = _Run(job)
        worker = threading.Thread(
            target=self._work,
            args=(run, caller, request, plan),
            name=f"generation-{job.job_id}",
            daemon=True,
        )
        worker.start()

        if not run.done.wait(timeout=max(deadline - self._monotonic(), 0.0)):
            with run.lock:
                # ロックを待つ間にワーカーが結果を確定していれば、そちらを使う
                if not run.settled:
                    run.timed_out = True
                    self._settle_timeout(run, caller, request)

        if run.response is not None:
            return run.response
        if run.error is not None:
            raise run.error
        raise ApiError(build_error(ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=job.job_id))

    def _work(
        self,
        run: _Run,
        caller: CallerContext,
        request: _JobTarget,
        plan: _Plan,
    ) -> None:
        """ワーカースレッドの本体。結果の確定はロックの中で、タイムアウト済みなら捨てる。"""
        recorder = _RecordingModel(self._model)
        try:
            if not self._start_processing(run, caller, request):
                return
            generated = self._generate(recorder, plan)
            with run.lock:
                if run.timed_out:
                    return  # Sync_Timeout を過ぎて failed にした。結果は保存しない（要件 16.7）
                self._settle_success(run, caller, request, plan, generated)
        except ApiError as error:
            self._settle_failure(run, caller, request, error.error, recorder, error)
        except Exception:
            logger.exception("生成の処理で予期しない例外が発生した")
            internal = build_error(
                ErrorCode.INTERNAL_ERROR, _INTERNAL_MESSAGE, job_id=run.job.job_id
            )
            self._settle_failure(run, caller, request, internal, recorder, None)
        finally:
            self._emit_model_metrics(recorder, caller)
            run.done.set()

    def _start_processing(self, run: _Run, caller: CallerContext, request: _JobTarget) -> bool:
        """queued を processing にして保存する。タイムアウト済みなら False。"""
        with run.lock:
            if run.timed_out:
                return False
            job = mark_processing(run.job, now=self._clock())
            self._save_job(caller, request, job)
            run.job = job
            return True

    def _generate(self, model: _RecordingModel, plan: _Plan) -> _Generated:
        """生成または校正を行い、後処理を終えた結果を返す。"""
        prompt = plan.prompt
        if prompt.generation_mode is GenerationMode.PROOFREAD:
            proofread = proofread_message(model, prompt)
            return _Generated(
                candidates=(proofread.candidate,),
                warnings=plan.style_warnings + proofread.warnings,
                model_id=proofread.model_id,
            )
        generated = generate_candidates(model, prompt, prompt.candidate_count)
        return _Generated(
            candidates=generated.candidates,
            warnings=plan.style_warnings + generated.warnings,
            model_id=generated.model_id,
        )

    def _save_job(self, caller: CallerContext, request: _JobTarget, job: GenerationJob) -> None:
        self._repo.put_job(
            caller.api_client_id,
            request.owner_id,
            job,
            ttl_days=caller.retention_days or DEFAULT_RETENTION_DAYS,
        )

    def _settle_success(
        self,
        run: _Run,
        caller: CallerContext,
        request: _JobTarget,
        plan: _Plan,
        generated: _Generated,
    ) -> None:
        """Candidate を保存して succeeded にする。``run.lock`` を持って呼ぶ。"""
        now = self._clock()
        job = record_model_usage(
            run.job,
            model_id=generated.model_id,
            template_version=self._config.template_version,
            now=now,
        )
        job = replace(job, warnings=generated.warnings)
        ttl_days = caller.retention_days or DEFAULT_RETENTION_DAYS
        # Candidate を 1 件ずつ、1 マイクロ秒ずつずらした作成日時で保存する。
        # 同じ日時だと SK の並びが Candidate_ID の乱数部分で決まり、返した順序が取得のたびに
        # 変わりうる（要件 2.11 は同じ順序を求める）。
        for offset, candidate in enumerate(generated.candidates):
            self._repo.put_candidates(
                caller.api_client_id,
                request.owner_id,
                job.job_id,
                [candidate],
                event_ref=plan.event_ref,
                platform=request.platform,
                created_at=job.created_at + timedelta(microseconds=offset),
                ttl_days=ttl_days,
            )
        succeeded = mark_succeeded(job, now=now)
        self._save_job(caller, request, succeeded)
        run.job = succeeded
        self._record_key(
            caller, request, succeeded.job_id, STATUS_SUCCEEDED, http_status=200, retryable=None
        )
        run.response = ApiResponse(
            200, build_envelope(succeeded, generated.candidates, succeeded.warnings).to_dict()
        )

    def _settle_failure(
        self,
        run: _Run,
        caller: CallerContext,
        request: _JobTarget,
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
                self._save_job(caller, request, failed)
                run.job = failed
                self._record_key(
                    caller,
                    request,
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

    def _settle_timeout(self, run: _Run, caller: CallerContext, request: _JobTarget) -> None:
        """Sync_Timeout を過ぎた Job を failed（timeout）にする。``run.lock`` を持って呼ぶ。"""
        error = build_error(ErrorCode.TIMEOUT, _TIMEOUT_MESSAGE, job_id=run.job.job_id)
        try:
            failed = mark_failed(run.job, now=self._clock(), error=error)
            self._save_job(caller, request, failed)
            run.job = failed
            self._record_key(
                caller,
                request,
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
        caller: CallerContext,
        request: _JobTarget,
        job_id: str,
        status: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        """Idempotency_Key の記録に最終の状態を残す。失敗しても応答は変えない。"""
        try:
            self._idem.record_result(
                caller.api_client_id,
                request.idempotency_key,
                job_id,
                status,
                http_status=http_status,
                error_code=error_code,
                retryable=retryable,
            )
        except Exception:
            # 記録の更新が遅れても、再送は Job の現在の状態で応答する
            logger.warning("Idempotency_Key の記録に結果を残せなかった")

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
