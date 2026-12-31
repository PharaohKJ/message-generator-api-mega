"""外部接続と AWS の認証情報を使わない生成モデルの偽実装（要件 26.5、26.6）。

入力のしるし ``[mock:...]`` を Instruction・追加の指示・Bullet_Points・Draft_Message・
Project 名・Event 名のいずれかに含めると、振る舞いが切り替わる（旧い構造では
イベント名・自由記述のスタイル指示を含む）。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from message_api.app.model_ports import ModelOutput, ModelUnavailableError, Prompt
from message_api.domain.context import (
    KIND_EVENT_DOCUMENT,
    KIND_EVENT_INFO,
    KIND_PROJECT_DOCUMENT,
    KIND_PROJECT_INFO,
)
from message_api.domain.counting import count_text_length
from message_api.domain.enums import ChangeKind, GenerationMode
from message_api.domain.models import Change
from message_api.infra.content_policy import POLICY_VIOLATION_MARK

MOCK_MODEL_ID = "mock-model"

MARK_TOO_LONG = "[mock:too_long]"
MARK_DUPLICATE = "[mock:duplicate]"
MARK_UNAVAILABLE = "[mock:unavailable]"
MARK_TIMEOUT = "[mock:timeout]"  # 秒数は ``[mock:timeout:5]`` のように付ける
MARK_POLICY_VIOLATION = POLICY_VIOLATION_MARK

# ``[mock:timeout]`` で待つ秒数の既定値
DEFAULT_TIMEOUT_SECONDS = 30

_TIMEOUT_PATTERN = re.compile(r"\[mock:timeout(?::(\d+))?\]")
_FULLWIDTH_SPACES = re.compile("\u3000{2,}")
_DEFAULT_EVENT_NAME = "イベント"


class MockGenerationModel:
    """入力のしるしで結果を切り替える GenerationModel の偽実装。

    ``sleep`` を差し替えると、``[mock:timeout]`` で実時間を使わずに試せる。
    """

    def __init__(
        self,
        model_id: str = MOCK_MODEL_ID,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._model_id = model_id
        self._sleep = sleep

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        texts = _marker_texts(prompt)
        joined = "\n".join(texts)

        if MARK_UNAVAILABLE in joined:
            raise ModelUnavailableError("Mock_Model: 一時的な障害を再現しました")
        timeout = _TIMEOUT_PATTERN.search(joined)
        if timeout:
            seconds = int(timeout.group(1)) if timeout.group(1) else DEFAULT_TIMEOUT_SECONDS
            self._sleep(seconds)

        if prompt.generation_mode is GenerationMode.PROOFREAD:
            return self._proofread(prompt, joined)

        if MARK_DUPLICATE in joined and prompt.previous_bodies:
            previous = prompt.previous_bodies
            bodies = [previous[i % len(previous)] for i in range(n)]
        else:
            bodies = [self._default_body(prompt, i) for i in range(n)]
            if MARK_TOO_LONG in joined:
                limit = prompt.platform_profile.max_length
                bodies = [body + "あ" * (limit + 1) for body in bodies]
        if MARK_POLICY_VIOLATION in joined:
            bodies = [f"{body}{MARK_POLICY_VIOLATION}" for body in bodies]
        return self._output(prompt, tuple(bodies))

    def _output(
        self,
        prompt: Prompt,
        candidates: tuple[str, ...],
        proofread_body: str | None = None,
        changes: tuple[Change, ...] = (),
    ) -> ModelOutput:
        output_texts = list(candidates) + ([proofread_body] if proofread_body is not None else [])
        return ModelOutput(
            candidates=candidates,
            model_id=self._model_id,
            input_tokens=sum(len(t) for t in _marker_texts(prompt)),
            output_tokens=sum(len(t) for t in output_texts),
            proofread_body=proofread_body,
            changes=changes,
        )

    @staticmethod
    def _default_body(prompt: Prompt, index: int) -> str:
        """既定の本文。既出の案の数だけ番号をずらし、再生成でも重ならないようにする。"""
        if prompt.context is not None:
            return _context_body(prompt, index)
        event = prompt.event_info
        name = (event.event_name if event and event.event_name else None) or _DEFAULT_EVENT_NAME
        number = len(prompt.previous_bodies) + index + 1
        profile = prompt.platform_profile
        tag_count = min(prompt.style_parameters.hashtag_count, profile.max_hashtags)
        tags = " ".join(f"#タグ{k + 1}" for k in range(tag_count))
        candidates = [
            f"{name}のお知らせです（案{number}）。{(' ' + tags) if tags else ''}",
            f"{name}（案{number}）",
        ]
        for body in candidates:
            if count_text_length(body, profile) <= profile.max_length:
                return body
        # イベント名が長すぎるときは、上限に収まるよう切り詰める
        suffix = f"（案{number}）"
        room = max(profile.max_length // 2 - len(suffix), 0)
        return f"{name[:room]}{suffix}"

    def _proofread(self, prompt: Prompt, joined: str) -> ModelOutput:
        draft = prompt.draft_message or ""
        changes = [
            Change(
                before=match.group(),
                after="\u3000",
                start=match.start(),
                end=match.end(),
                kind=ChangeKind.NOTATION,
                reason="連続する全角スペースを 1 つにしました",
            )
            for match in _FULLWIDTH_SPACES.finditer(draft)
        ]
        if MARK_TOO_LONG in joined:
            padding = "あ" * (prompt.platform_profile.max_length + 1)
            changes.append(
                Change(
                    before="",
                    after=padding,
                    start=len(draft),
                    end=len(draft),
                    kind=ChangeKind.LENGTH_ADJUSTMENT,
                    reason="文字数の上限を超える追記を再現しました",
                )
            )
        body = draft
        for change in reversed(changes):
            body = body[: change.start] + change.after + body[change.end :]
        return self._output(prompt, (), proofread_body=body, changes=tuple(changes))


def context_marker(prompt: Prompt) -> str:
    """本文の先頭に付ける、Context の件数と切り詰めの有無のしるし。

    例: ``[ctx p=2 e=1 pd=1 ed=0 t=0]``（p は Project の Info、e は Event の Info、
    pd は Project の Document、ed は Event の Document の、Context に入った件数。
    t は切り詰めまたは省略があれば 1）。Test_Scenario が、プロンプトの組み立てを確かめる。
    """
    context = prompt.context
    if context is None:
        return ""
    counts = {
        KIND_PROJECT_INFO: 0,
        KIND_EVENT_INFO: 0,
        KIND_PROJECT_DOCUMENT: 0,
        KIND_EVENT_DOCUMENT: 0,
    }
    for item in context.items:
        counts[item.kind] += 1
    return (
        f"[ctx p={counts[KIND_PROJECT_INFO]} e={counts[KIND_EVENT_INFO]} "
        f"pd={counts[KIND_PROJECT_DOCUMENT]} ed={counts[KIND_EVENT_DOCUMENT]} "
        f"t={1 if context.truncated else 0}]"
    )


def _context_body(prompt: Prompt, index: int) -> str:
    """新しい構造の既定の本文。しるしの後に、Event 名（なければ Project 名）のお知らせを続ける。

    上限に収まらないときは、収まる形（タグなし、しるしなし、名前の切り詰め）に順に落とす。
    """
    context = prompt.context
    assert context is not None  # noqa: S101 呼び出し側が確かめている
    name = (context.event.name if context.event else None) or context.project_name
    number = len(prompt.previous_bodies) + index + 1
    profile = prompt.platform_profile
    tag_count = min(prompt.style_parameters.hashtag_count, profile.max_hashtags)
    tags = " ".join(f"#タグ{k + 1}" for k in range(tag_count))
    marker = context_marker(prompt)
    full = f"{name}のお知らせです（案{number}）。{(' ' + tags) if tags else ''}"
    short = f"{name}（案{number}）"
    for core in (full, short):
        for head in (marker, ""):
            body = f"{head}{core}"
            if count_text_length(body, profile) <= profile.max_length:
                return body
    suffix = f"（案{number}）"
    room = max(profile.max_length // 2 - len(suffix), 0)
    return f"{name[:room]}{suffix}"


def _marker_texts(prompt: Prompt) -> list[str]:
    """しるしを探す対象の文字列を集める。"""
    texts: list[str] = list(prompt.bullet_points or ())
    if prompt.instruction:
        texts.append(prompt.instruction)
    if prompt.context is not None:
        texts.append(prompt.context.project_name)
        if prompt.context.event is not None:
            texts.append(prompt.context.event.name)
    if prompt.draft_message:
        texts.append(prompt.draft_message)
    if prompt.event_info and prompt.event_info.event_name:
        texts.append(prompt.event_info.event_name)
    if prompt.style_instruction:
        texts.append(prompt.style_instruction)
    if prompt.additional_instruction:
        texts.append(prompt.additional_instruction)
    return texts
