"""生成モデルと内容検査のポート（要件 13、14.5、24.4）。

アプリ層はこのポートだけに依存し、本番は Bedrock と Guardrails、
テストと検証は Mock_Model と素通りの実装を差す。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from message_api.domain.context import AssembledContext
from message_api.domain.enums import ErrorCode, GenerationMode, ProofreadLevel, UrlPolicy
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import (
    Change,
    EventInfo,
    PlatformProfile,
    ProjectContext,
    StyleParameters,
)


class ModelUnavailableError(ApiError):
    """生成モデルが一時的に使えないときの例外（Bedrock の ThrottlingException を含む）。

    ApiError の model_unavailable（503、retryable=true）にそのまま写せる（要件 14.5）。
    """

    def __init__(self, message: str = "生成モデルが一時的に利用できません") -> None:
        super().__init__(build_error(ErrorCode.MODEL_UNAVAILABLE, message))


class ContentCheckUnavailableError(ApiError):
    """内容検査を完了できないときの例外。content_check_unavailable に写せる（要件 13.6）。"""

    def __init__(self, message: str = "内容の検査を完了できませんでした") -> None:
        super().__init__(build_error(ErrorCode.CONTENT_CHECK_UNAVAILABLE, message))


@dataclass(frozen=True)
class Prompt:
    """生成・校正の指示を表す値オブジェクト。

    ``reference_bodies`` は Reference_Message の本文、``previous_bodies`` は既出の案の本文。
    ``candidate_count`` は依頼された候補数。
    ``additional_instruction`` は再生成の追加指示（引き継いだ分を古い順に改行でつないだもの）、
    ``rewrite_target_body`` は再生成で Candidate_ID を指定したときの書き直す対象の本文。
    """

    generation_mode: GenerationMode
    platform_id: str
    platform_profile: PlatformProfile
    style_parameters: StyleParameters
    template_version: str
    style_instruction: str | None = None
    additional_instruction: str | None = None
    rewrite_target_body: str | None = None
    event_info: EventInfo | None = None
    bullet_points: tuple[str, ...] | None = None
    draft_message: str | None = None
    proofread_level: ProofreadLevel | None = None
    reference_bodies: tuple[str, ...] = ()
    previous_bodies: tuple[str, ...] = ()
    candidate_count: int = 1
    # 固定ハッシュタグ（REQ-02）。指定があれば、これを必ず本文に含める
    fixed_hashtags: tuple[str, ...] = ()
    # 固定ハッシュタグ以外のハッシュタグを生成してよいか（既定は不可）
    allow_additional_hashtags: bool = False
    # ハッシュタグの数が依頼で明示されたか。校正で、明示がなければ下書きの数を保つ
    hashtag_count_explicit: bool = False
    # イベントが属するプロジェクトの共通情報（REQ-09）
    project_context: ProjectContext | None = None
    # 今回の投稿で案内したい内容・目的（REQ-01）。generate と from_bullets で使う
    content_instruction: str | None = None
    # event_info.url を本文に書くかどうかの方針（REQ-04）
    include_event_url: UrlPolicy = UrlPolicy.REQUIRED
    # 前回の案の誤りを直させる指示（日時の不一致で再生成するときに付ける）
    correction_notes: tuple[str, ...] = ()
    # --- プロジェクト・イベント中心の構造 ---
    # 生成の指示文（generate と from_bullets で必須。proofread では校正の方針）。
    # 再生成の追加の指示は ``additional_instruction``（古い順に改行でつないだもの）に入れる。
    instruction: str | None = None
    # system プロンプトの背景資料（Project と Event の Info・Document）。あれば新しい構造の
    # プロンプトを組み立てる。
    context: AssembledContext | None = None
    # system プロンプトに入れる今日の日付（「来週」などの相対表現を扱うため）
    today: date | None = None
    # 整合性の照合の根拠にする Event の開始・終了日時
    event_range: tuple[datetime | None, datetime | None] = (None, None)


@dataclass(frozen=True)
class ModelOutput:
    """生成モデルの出力。

    ``candidates`` は生成の候補の本文。校正のときは空で、``proofread_body`` と
    ``changes`` に校正後の本文と変更一覧を入れる。生成のときの ``proofread_body`` は None。
    """

    candidates: tuple[str, ...]
    model_id: str
    input_tokens: int
    output_tokens: int
    proofread_body: str | None = None
    changes: tuple[Change, ...] = ()
    # from_bullets で、モデルが「内容を盛り込んだ」と答えた要点の番号（先頭を 1 とする）。
    # ``candidates`` と同じ順で並べる。要素が None の案は、モデルが答えていない。
    # 空のタプルは、モデルから情報を得ていないことを表す（REQ-08）。
    reflected_bullets: tuple[tuple[int, ...] | None, ...] = ()


class GenerationModel(Protocol):
    """文章を生成・校正するモデル。"""

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        """n 件の候補（校正のときは校正結果）を返す。

        一時的な障害のときは ModelUnavailableError を出す。
        """
        ...


@dataclass(frozen=True)
class PolicyViolation:
    """違反 1 分類と、その対象の添字（入力の一覧または本文の一覧の位置）。"""

    category: str
    indices: tuple[int, ...]


@dataclass(frozen=True)
class PolicyResult:
    """内容検査の結果。違反なしなら violations が空。"""

    violations: tuple[PolicyViolation, ...] = ()

    @property
    def has_violation(self) -> bool:
        return len(self.violations) > 0


class ContentPolicy(Protocol):
    """入力と出力の内容検査（要件 13）。

    検査を完了できないときは ContentCheckUnavailableError を出す。
    """

    def check_input(self, texts: list[str]) -> PolicyResult: ...

    def check_output(self, bodies: list[str]) -> PolicyResult: ...
