"""Project・Event・Document の ID の採番（純粋関数）。

ID は接頭辞と ULID 風の 26 文字で、時刻順に並ぶ。ID の採番は app 層が行い、repository は行わない。
"""

from __future__ import annotations

from message_api.domain.job_state import new_ulid

PROJECT_ID_PREFIX = "prj_"
EVENT_ID_PREFIX = "evt_"
DOCUMENT_ID_PREFIX = "doc_"


def new_project_id() -> str:
    """一意な Project_ID を発行する。"""
    return PROJECT_ID_PREFIX + new_ulid()


def new_event_id() -> str:
    """一意な Event_ID を発行する。"""
    return EVENT_ID_PREFIX + new_ulid()


def new_document_id() -> str:
    """一意な Document_ID を発行する。"""
    return DOCUMENT_ID_PREFIX + new_ulid()
