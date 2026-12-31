"""Context（system プロンプトに入れる背景資料）の組み立て（純粋関数）。
Project と Event の Info・Document を、Context_Budget（既定 12,000 文字）に収まるように
優先順位の高い順に入れる。収まらない分は切り詰めるか省き、その記録を残す。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from message_api.domain.datetime_format import annotate_iso_value, format_datetime_with_weekday
from message_api.domain.models import (
    CONTEXT_BUDGET_CHARS,
    CONTEXT_DOCUMENT_CAP_CHARS,
    CONTEXT_MIN_PARTIAL_CHARS,
    ContextSummary,
    Document,
    Event,
    InfoItem,
    Project,
)

# 入れる順（優先順位の高い順）の区分。応答の ``context.omitted_items`` の種別と同じ値。
KIND_EVENT_INFO = "event_info"
KIND_PROJECT_INFO = "project_info"
KIND_EVENT_DOCUMENT = "event_document"
KIND_PROJECT_DOCUMENT = "project_document"
# Document を切り詰めたときに本文の末尾へ付ける印（文字数には数えない）。
TRUNCATION_MARK = "…（以下省略）"


@dataclass(frozen=True)
class ContextItem:
    """Context に入れる 1 項目。``text`` は切り詰め後で、Info は曜日の注記を含む。"""

    kind: str
    name: str
    text: str
    truncated: bool


@dataclass(frozen=True)
class OmittedItem:
    """入らなかった項目。``name`` は Info の key、または Document の title。"""

    kind: str
    name: str


@dataclass(frozen=True)
class EventHeader:
    """Event の見出し。日時は曜日つきの文字列。"""

    name: str
    starts_at: str | None
    ends_at: str | None


@dataclass(frozen=True)
class AssembledContext:
    """組み立てた Context。``used_chars`` は見出しと入れた項目の文字数の合計。"""

    project_name: str
    event: EventHeader | None
    items: tuple[ContextItem, ...]
    omitted: tuple[OmittedItem, ...]
    budget_chars: int
    used_chars: int

    @property
    def truncated(self) -> bool:
        """切り詰めた項目、または省いた項目があるか。"""
        return bool(self.omitted) or any(item.truncated for item in self.items)


@dataclass(frozen=True)
class _Candidate:
    """優先順に並べた入力の項目。``is_document`` の項目だけを切り詰められる。"""

    kind: str
    name: str
    text: str
    is_document: bool
    truncated: bool


def _info_candidates(kind: str, info: Sequence[InfoItem], language: str) -> list[_Candidate]:
    ordered = sorted(info, key=lambda item: item.key)
    return [
        _Candidate(kind, item.key, annotate_iso_value(item.value, language=language), False, False)
        for item in ordered
    ]


def _document_candidates(
    kind: str, documents: Sequence[Document], cap_chars: int
) -> list[_Candidate]:
    ordered = sorted(documents, key=lambda doc: (doc.created_at, doc.document_id))
    result: list[_Candidate] = []
    for doc in ordered:
        over = len(doc.body) > cap_chars
        text = doc.body[:cap_chars] if over else doc.body
        result.append(_Candidate(kind, doc.title, text, True, over))
    return result


def assemble_context(
    project: Project,
    event: Event | None,
    project_info: Sequence[InfoItem],
    event_info: Sequence[InfoItem],
    project_documents: Sequence[Document],
    event_documents: Sequence[Document],
    *,
    output_language: str,
    budget_chars: int = CONTEXT_BUDGET_CHARS,
    document_cap_chars: int = CONTEXT_DOCUMENT_CAP_CHARS,
    min_partial_chars: int = CONTEXT_MIN_PARTIAL_CHARS,
) -> AssembledContext:
    """Context を組み立てる。

    Event の日時と、ISO 8601 の日付・日時だけの Info の値には、``output_language`` の表記で
    曜日を添える（``domain/i18n.py``）。

    1. 見出し（Project 名、Event 名と日時）は常に入れ、その文字数を予算から引く。
    2. 残りを、Event の Info → Project の Info → Event の Document → Project の Document の順
       に見る。Info は key の昇順、Document は作成の古い順。Event がなければ Event 側は空。
    3. 項目の文字数は ``len(name) + len(text)``。Document は 1 件 ``document_cap_chars`` まで。
    4. 収まる項目はそのまま入れる。収まらない項目に当たったら、Document で、残りから title の
       文字数を引いた値が ``min_partial_chars`` 以上のときだけ、その文字数まで切って入れ、
       予算を使い切る。それ以外は入れない。いずれの場合も、それより後の項目は入れず
       ``omitted`` に記録する。入る項目は、優先順の先頭から連続した部分になる。
    """
    header = None
    heading_chars = len(project.name)
    if event is not None:
        starts = (
            None
            if event.starts_at is None
            else format_datetime_with_weekday(event.starts_at, language=output_language)
        )
        ends = (
            None
            if event.ends_at is None
            else format_datetime_with_weekday(event.ends_at, language=output_language)
        )
        header = EventHeader(event.name, starts, ends)
        heading_chars += len(event.name) + len(starts or "") + len(ends or "")
    ordered: list[_Candidate] = [
        *_info_candidates(
            KIND_EVENT_INFO, event_info if event is not None else (), output_language
        ),
        *_info_candidates(KIND_PROJECT_INFO, project_info, output_language),
        *_document_candidates(
            KIND_EVENT_DOCUMENT, event_documents if event is not None else (), document_cap_chars
        ),
        *_document_candidates(KIND_PROJECT_DOCUMENT, project_documents, document_cap_chars),
    ]
    used = heading_chars
    remaining = max(0, budget_chars - heading_chars)
    items: list[ContextItem] = []
    omitted: list[OmittedItem] = []
    for index, candidate in enumerate(ordered):
        size = len(candidate.name) + len(candidate.text)
        if size <= remaining:
            text = candidate.text + (TRUNCATION_MARK if candidate.truncated else "")
            items.append(ContextItem(candidate.kind, candidate.name, text, candidate.truncated))
            remaining -= size
            used += size
            continue
        room = remaining - len(candidate.name)
        rest = ordered[index + 1 :]
        if candidate.is_document and room >= min_partial_chars:
            text = candidate.text[:room] + TRUNCATION_MARK
            items.append(ContextItem(candidate.kind, candidate.name, text, True))
            used += remaining
            remaining = 0
        else:
            rest = ordered[index:]
        omitted.extend(OmittedItem(c.kind, c.name) for c in rest)
        break
    return AssembledContext(
        project_name=project.name,
        event=header,
        items=tuple(items),
        omitted=tuple(omitted),
        budget_chars=budget_chars,
        used_chars=used,
    )


_KINDS = (KIND_EVENT_INFO, KIND_PROJECT_INFO, KIND_EVENT_DOCUMENT, KIND_PROJECT_DOCUMENT)


def summarize_context(context: AssembledContext) -> ContextSummary:
    """応答の ``context`` に載せる要約を作る。区分ごとの件数は、入れた項目の数。"""
    counts = dict.fromkeys(_KINDS, 0)
    for item in context.items:
        counts[item.kind] += 1
    return ContextSummary(
        budget_chars=context.budget_chars,
        used_chars=context.used_chars,
        included_counts=counts,
        truncated_items=tuple(
            {"kind": item.kind, "name": item.name} for item in context.items if item.truncated
        ),
        omitted_items=tuple({"kind": o.kind, "name": o.name} for o in context.omitted),
    )
