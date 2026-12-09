"""ヘルスチェック用の DynamoDB プローブと、起動時の読み込みの結果（要件 23.8、23.9、24.6）。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)

HEALTH_PK = "HEALTH"
HEALTH_SK = "PROBE"
# プローブが書く項目の保持秒数（TTL で自動的に消える）。
_PROBE_TTL_SECONDS = 300
# ヘルスチェックの応答は 1 秒以内（要件 23.8、23.9）。プローブはそれより短くする。
DEFAULT_TIMEOUT_SECONDS = 0.8


def build_probe_config(timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> Config:
    """プローブ用の Table リソースを作るときに渡す botocore の設定を返す。

    boto3 の呼び出しのタイムアウトと再試行は、Table リソースを作る側で次のように設定する。
    ``boto3.resource("dynamodb", config=build_probe_config()).Table(name)``。
    再試行はしない。1 回の呼び出しで 1 秒を超えないようにするため。
    """
    return Config(
        connect_timeout=timeout_seconds / 2,
        read_timeout=timeout_seconds / 2,
        retries={"max_attempts": 0, "mode": "standard"},
    )


class DynamoHealthProbe:
    """専用のヘルスチェック用キー（PK=HEALTH、SK=PROBE）への読み書きで可否を判定する。

    GetItem で読み、短い TTL つきの PutItem で書く。ClientError、通信エラー、
    タイムアウトは「読み書きできない」と判定する。
    ``table`` は ``build_probe_config()`` の設定で作った Table リソースを渡すこと。
    """

    def __init__(self, table: Any, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._table = table
        self._timeout_seconds = timeout_seconds

    def check(self) -> bool:
        """保存データを読み書きできれば True を返す。"""
        started = time.monotonic()
        try:
            self._table.get_item(Key={"PK": HEALTH_PK, "SK": HEALTH_SK})
            self._table.put_item(
                Item={
                    "PK": HEALTH_PK,
                    "SK": HEALTH_SK,
                    "ttl": int(time.time()) + _PROBE_TTL_SECONDS,
                }
            )
        except (ClientError, BotoCoreError):
            logger.warning("ヘルスチェックで保存データを読み書きできなかった")
            return False
        # 呼び出しごとのタイムアウトの設定漏れがあっても、全体の所要時間で判定する。
        return (time.monotonic() - started) <= self._timeout_seconds


@dataclass(frozen=True)
class StartupStatus:
    """起動時の読み込みの結果。値は持たず、読み込めなかった項目の名前だけを持つ。"""

    failed_names: tuple[str, ...]
    recorded_at: datetime

    @property
    def ok(self) -> bool:
        """すべて読み込めたかどうか。"""
        return not self.failed_names


def load_startup_requirements(loaders: Mapping[str, Callable[[], object]]) -> StartupStatus:
    """起動時に必要な秘密情報・設定を読み込み、失敗した項目の名前を集める（要件 24.6）。

    各ローダーを呼び、例外を出したものの名前を記録する。ローダーの値は返さず、記録もしない。
    例外の内容にも秘密が含まれうるので、ログには名前だけを出す。
    """
    failed: list[str] = []
    for name, loader in loaders.items():
        try:
            loader()
        except Exception:
            failed.append(name)
            logger.error("起動時に必要な項目を読み込めなかった: %s", name)
    return StartupStatus(failed_names=tuple(failed), recorded_at=datetime.now(UTC))
