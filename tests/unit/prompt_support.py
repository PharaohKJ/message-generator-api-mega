"""ユニットテストで共有する、Context つきの Prompt の組み立て。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from message_api.app.model_ports import Prompt
from message_api.domain.context import AssembledContext, assemble_context
from message_api.domain.enums import GenerationMode
from message_api.domain.models import (
    Document,
    Event,
    InfoItem,
    PlatformProfile,
    Project,
    StyleParameters,
)

NOW = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
PROFILE = PlatformProfile(
    max_length=140, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters("friendly", "polite", "short", "few", 2, "ja")


def make_context(
    *,
    project_name: str = "春の祭り",
    event: Event | None = None,
    project_info: list[InfoItem] | None = None,
    event_info: list[InfoItem] | None = None,
    project_documents: list[Document] | None = None,
    event_documents: list[Document] | None = None,
    budget: int = 12_000,
) -> AssembledContext:
    """Project 名だけ（Event、Info、Document なし）の Context を既定にする。"""
    project = Project("prj_1", project_name, (), 1, NOW, NOW)
    return assemble_context(
        project,
        event,
        project_info or [],
        event_info or [],
        project_documents or [],
        event_documents or [],
        budget_chars=budget,
        output_language="ja",
    )


def make_prompt(**kwargs: Any) -> Prompt:
    """Context つきの Prompt。``context`` を渡さなければ Project 名だけの Context を使う。"""
    base: dict[str, Any] = {
        "generation_mode": GenerationMode.GENERATE,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": STYLE,
        "template_version": "v2",
        "context": make_context(),
        "instruction": "開催を告知する",
        "today": date(2026, 4, 1),
    }
    base.update(kwargs)
    return Prompt(**base)
