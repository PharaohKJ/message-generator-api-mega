"""構造化ログ（要件 23.1、23.2、23.3）。

- リクエストごとに 1 件のログ ``RequestLog`` を JSON で出す。
- 出力する項目は許可リスト方式で決める。許可していないキーは ``redact`` が落とす。
  認証情報、署名用シークレット、利用者の入力（Event_Info など）、Candidate の本文が
  予期せず混入しても、キーが許可リストにない限り出力されない。
- 許可したキーの値も、型と形（長さ、文字種）を検査し、合わない値は落とす。
- 例外はメッセージとスタックトレースに入力が混ざりうるため、型名だけに丸める。
- 秘匿は ``redact`` と ``RequestLog.to_record`` に集約した純粋な関数で行う。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TextIO

from message_api.observability.constants import (
    KEY_API_CLIENT_ID,
    KEY_CORRELATION_ID,
    KEY_DURATION_MS,
    KEY_ERROR_CODE,
    KEY_HTTP_STATUS,
    KEY_JOB_ID,
    KEY_OPERATION,
)

# リクエストログの受信日時のキー
KEY_RECEIVED_AT = "received_at"
# 一般のログ（アプリケーションログ）のキー
KEY_TIMESTAMP = "timestamp"
KEY_LEVEL = "level"
KEY_LOGGER = "logger"
KEY_MESSAGE = "message"
# 例外は型名だけを出す
KEY_ERROR_TYPE = "error_type"

# 出力を許可するキー。ここにないキーは落とす。
ALLOWED_LOG_KEYS: frozenset[str] = frozenset(
    {
        KEY_RECEIVED_AT,
        KEY_TIMESTAMP,
        KEY_LEVEL,
        KEY_LOGGER,
        KEY_MESSAGE,
        KEY_ERROR_TYPE,
        KEY_OPERATION,
        KEY_API_CLIENT_ID,
        KEY_JOB_ID,
        KEY_CORRELATION_ID,
        KEY_HTTP_STATUS,
        KEY_ERROR_CODE,
        KEY_DURATION_MS,
    }
)

# 識別子（Job_ID、API_Client の識別子）に許す形。本文のような長い文字列を通さない。
_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")
# 操作名とエラーコードに許す形
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
# Correlation_ID は 1 文字以上 128 文字以下（要件 3.8）
_CORRELATION_MAX = 128
# メッセージの最大長。長い本文の丸ごとの貼り付けを防ぐ。
_MESSAGE_MAX = 1000

# メッセージに混ざった認証情報の形を伏せる
_BEARER_PATTERN = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]+")
_AUTH_HEADER_PATTERN = re.compile(r"(?i)\b(authorization|x-api-key)\b\s*[:=]\s*\S+(\s+\S+)?")
REDACTED = "[REDACTED]"

# logging.LogRecord が標準で持つ属性。これ以外は extra として扱う。
_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}


def scrub_text(text: str) -> str:
    """文字列に混ざった認証情報の形（Bearer トークン、Authorization ヘッダ）を伏せる。"""
    text = _AUTH_HEADER_PATTERN.sub(REDACTED, text)
    text = _BEARER_PATTERN.sub(REDACTED, text)
    return text[:_MESSAGE_MAX]


def _clean_id(value: Any) -> str | None:
    if isinstance(value, str) and _ID_PATTERN.match(value):
        return value
    return None


def _clean_name(value: Any) -> str | None:
    if isinstance(value, str) and _NAME_PATTERN.match(value):
        return value
    return None


def _clean_correlation_id(value: Any) -> str | None:
    if isinstance(value, str) and 1 <= len(value) <= _CORRELATION_MAX:
        return scrub_text(value)
    return None


def _clean_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _clean_number(value: Any) -> float | int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _clean_text(value: Any) -> str | None:
    if isinstance(value, str):
        return scrub_text(value)
    return None


def _clean_job_ids(value: Any) -> list[str] | None:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return None
    ids: list[str] = []
    for item in value:
        cleaned = _clean_id(item)
        if cleaned is not None and cleaned not in ids:
            ids.append(cleaned)
    return ids


_CLEANERS = {
    KEY_RECEIVED_AT: _clean_text,
    KEY_TIMESTAMP: _clean_text,
    KEY_LEVEL: _clean_name,
    KEY_LOGGER: _clean_text,
    KEY_MESSAGE: _clean_text,
    KEY_ERROR_TYPE: _clean_name,
    KEY_OPERATION: _clean_name,
    KEY_API_CLIENT_ID: _clean_id,
    KEY_JOB_ID: _clean_job_ids,
    KEY_CORRELATION_ID: _clean_correlation_id,
    KEY_HTTP_STATUS: _clean_int,
    KEY_ERROR_CODE: _clean_name,
    KEY_DURATION_MS: _clean_number,
}


def redact(record: Mapping[str, Any]) -> dict[str, Any]:
    """ログに出してよい項目だけを取り出す（許可リスト方式）。

    許可していないキーは落とす。許可したキーも、型と形が合わない値は落とす。
    値が None の項目も落とす。入力は変更しない。
    """
    cleaned: dict[str, Any] = {}
    for key, value in record.items():
        cleaner = _CLEANERS.get(key) if isinstance(key, str) else None
        if cleaner is None or value is None:
            continue
        result = cleaner(value)
        if result is not None:
            cleaned[key] = result
    return cleaned


def exception_type_name(exc: BaseException | None) -> str | None:
    """例外の型名だけを返す。メッセージとスタックトレースは入力が混ざりうるので使わない。"""
    if exc is None:
        return None
    return type(exc).__name__


@dataclass(frozen=True)
class RequestLog:
    """リクエストごとの 1 件のログ（要件 23.1）。"""

    received_at: datetime
    operation: str | None
    http_status: int
    duration_ms: float
    api_client_id: str | None = None
    job_ids: tuple[str, ...] = ()
    correlation_id: str | None = None
    error_code: str | None = None

    def to_record(self) -> dict[str, Any]:
        """許可リストを通した、出力用の辞書を返す。"""
        received = self.received_at
        if received.tzinfo is None:
            received = received.replace(tzinfo=UTC)
        return redact(
            {
                KEY_RECEIVED_AT: received.isoformat(),
                KEY_OPERATION: self.operation,
                KEY_API_CLIENT_ID: self.api_client_id,
                KEY_JOB_ID: list(self.job_ids),
                KEY_CORRELATION_ID: self.correlation_id,
                KEY_HTTP_STATUS: self.http_status,
                KEY_ERROR_CODE: self.error_code,
                KEY_DURATION_MS: round(self.duration_ms, 3),
            }
        )


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in record.__dict__.items() if k not in _STANDARD_RECORD_ATTRS}


class RedactingFilter(logging.Filter):
    """すべてのログに秘匿を適用する。

    - 許可リストにない extra を落とす。
    - 例外情報を型名だけにする（メッセージとスタックトレースを捨てる）。
    - メッセージに混ざった認証情報の形を伏せる。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and record.exc_info[1] is not None:
            record.__dict__[KEY_ERROR_TYPE] = exception_type_name(record.exc_info[1])
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        kept = redact(_extra_fields(record))
        for key in _extra_fields(record):
            del record.__dict__[key]
        record.__dict__.update(kept)
        record.msg = scrub_text(record.getMessage())
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    """ログを 1 行の JSON にする。出力するキーは許可リストだけ。"""

    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = {
            KEY_TIMESTAMP: datetime.fromtimestamp(record.created, UTC).isoformat(),
            KEY_LEVEL: record.levelname,
            KEY_LOGGER: record.name,
            KEY_MESSAGE: record.getMessage(),
        }
        if record.exc_info and record.exc_info[1] is not None:
            fields[KEY_ERROR_TYPE] = exception_type_name(record.exc_info[1])
        fields.update(_extra_fields(record))
        return json.dumps(redact(fields), ensure_ascii=False, separators=(",", ":"))


def configure_logging(
    name: str = "message_api",
    *,
    stream: TextIO | None = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """アプリケーションのロガーを JSON 出力と秘匿フィルター付きで設定して返す。

    ハンドラーにフィルターを付けるので、子ロガーから伝播したログにも適用される。
    繰り返し呼んでも、ハンドラーは 1 つだけにする。
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        if getattr(handler, "_message_api_handler", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler._message_api_handler = True  # type: ignore[attr-defined]
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    return logger


def log_request(logger: logging.Logger, request_log: RequestLog) -> None:
    """リクエストログを 1 件出す。"""
    logger.info("request", extra=request_log.to_record())
