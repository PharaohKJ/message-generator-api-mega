"""API ハンドラの Lambda の起動処理（要件 24.3、24.6）。

初期化時に、必要な設定（SSM のモデル識別子・Platform_Profile・Style_Preset）と
秘密情報（Secrets Manager のシークレット）を読み込めるかを確かめる。読み込めなかった
項目は、値ではなく「名前」だけを ``StartupStatus`` に集める。

- ``bootstrap``: 起動時の読み込みを行い、結果を ``Bootstrap`` で返す。
- ``guard_request``: ヘルスチェックを除くリクエストを、読み込みに失敗しているときは
  503（service_unavailable）の ``ApiError`` を返して止める。
- ヘルスチェックは ``Bootstrap.startup_errors`` を ``check_health`` に渡して異常（503）にする。

秘密情報の値は、この確認のために 1 度読むだけで保持せず、ログにも出さない。
Lambda への環境変数には、SSM のパラメータ名とシークレットの ARN（名前）だけを渡す
（値は渡さない。要件 24.3）。Lambda ハンドラ本体（タスク 6.3）がこの部品を使う。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.infra.health_probe import StartupStatus, load_startup_requirements

# Lambda の環境変数の名前（値は SSM のパラメータ名とシークレットの ARN）
ENV_MODEL_ID_PARAMETER = "MODEL_ID_PARAMETER_NAME"
ENV_PLATFORMS_PARAMETER = "PLATFORMS_PARAMETER_NAME"
ENV_STYLE_PRESETS_PARAMETER = "STYLE_PRESETS_PARAMETER_NAME"
ENV_CLIENT_CREDENTIALS_SECRET = "CLIENT_CREDENTIALS_SECRET_ARN"

# 失敗した項目としてログと StartupStatus に出す名前（値は含まない）
ITEM_MODEL_ID = "model_id"
ITEM_PLATFORMS = "platforms"
ITEM_STYLE_PRESETS = "style_presets"
ITEM_CLIENT_CREDENTIALS = "client_credentials_secret"

# 起動の失敗中でも処理するのはヘルスチェックだけ
HEALTH_OPERATION = "health"


@dataclass(frozen=True)
class Bootstrap:
    """起動処理の結果。"""

    status: StartupStatus

    @property
    def startup_errors(self) -> tuple[str, ...]:
        """読み込めなかった項目の名前（``check_health`` の startup_errors に渡す）。"""
        return self.status.failed_names

    @property
    def ok(self) -> bool:
        """すべて読み込めたかどうか。"""
        return self.status.ok


def _ssm_loader(ssm_client: Any, environ: Mapping[str, str], env_name: str) -> Callable[[], object]:
    def load() -> object:
        # 環境変数がなければ KeyError、SSM から取れなければ ClientError になる
        value = ssm_client.get_parameter(Name=environ[env_name], WithDecryption=True)
        return value["Parameter"]["Value"]

    return load


def _secret_loader(
    secrets_client: Any, environ: Mapping[str, str], env_name: str
) -> Callable[[], object]:
    def load() -> object:
        response = secrets_client.get_secret_value(SecretId=environ[env_name])
        # 値の有無だけを確かめる。値そのものは返さず、保持もしない。
        if "SecretString" not in response and "SecretBinary" not in response:
            raise ValueError("シークレットに値がありません")
        return True

    return load


def bootstrap(environ: Mapping[str, str], ssm_client: Any, secrets_client: Any) -> Bootstrap:
    """起動時に必要な設定と秘密情報を読み込み、結果を返す（要件 24.6）。

    読み込めなかった項目の名前は ``load_startup_requirements`` がログに記録する。
    値と例外の内容は記録しない。
    """
    loaders: dict[str, Callable[[], object]] = {
        ITEM_MODEL_ID: _ssm_loader(ssm_client, environ, ENV_MODEL_ID_PARAMETER),
        ITEM_PLATFORMS: _ssm_loader(ssm_client, environ, ENV_PLATFORMS_PARAMETER),
        ITEM_STYLE_PRESETS: _ssm_loader(ssm_client, environ, ENV_STYLE_PRESETS_PARAMETER),
        ITEM_CLIENT_CREDENTIALS: _secret_loader(
            secrets_client, environ, ENV_CLIENT_CREDENTIALS_SECRET
        ),
    }
    return Bootstrap(status=load_startup_requirements(loaders))


def guard_request(boot: Bootstrap, operation: str) -> ApiError | None:
    """ヘルスチェックを除くリクエストを、起動時の読み込みに失敗していれば止める。

    処理してよければ None を返す。失敗していれば 503・service_unavailable・
    retryable=true の ``ApiError`` を返す（呼び出し側が送出または応答に変換する）。
    応答に項目の名前は含めない。
    """
    if operation == HEALTH_OPERATION or boot.ok:
        return None
    return ApiError(build_error(ErrorCode.SERVICE_UNAVAILABLE, "サービスを利用できません"))
