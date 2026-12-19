"""環境（dev / stg / prod）ごとの設定値。

環境差はここの辞書と環境名だけに閉じ込める。スタックの定義は環境によって分岐させない。
"""

from dataclasses import dataclass

ENV_NAMES = ("dev", "stg", "prod")


@dataclass(frozen=True)
class ApiClientRateLimit:
    """上限を個別に設定する API_Client の流量制限（要件 22.1）。"""

    # API_Client の識別子（リソース名に使う。英数字とハイフン）
    client_id: str
    # register_client が生成した流量キー（usageIdentifierKey）。API キーの値になる（20 文字以上）。
    usage_identifier_key: str
    # 1 秒あたりのリクエスト数の上限（1〜1,000）
    rate_limit_per_second: int
    # バースト。省略（0）なら上限の 2 倍にする。
    burst_limit: int = 0


@dataclass(frozen=True)
class EnvConfig:
    """1 つの環境の設定値。"""

    # 環境名（リソース名の接尾辞になる）
    name: str
    # テーブルの削除保護とリソースの保持（RETAIN）を有効にするか
    protect_data: bool
    # 生成モデルの識別子（SSM に置く）。東京リージョン（ap-northeast-1）の bedrock-runtime で、
    # 推論プロファイルなしのオンデマンド（直呼び）で呼べるモデルにする（初版の方針）。
    # 現時点で Anthropic の Claude は東京でオンデマンド直呼びできず（jp.* などの推論プロファイルが
    # 必要）、Amazon Nova Lite を既定にしている。Claude へ切り替えるときは、IAM に推論プロファイルの
    # ARN を足したうえで、デプロイ前に scripts/verify_model_access.py で確かめる。
    model_id: str = "amazon.nova-lite-v1:0"
    # 生成モデルの切り替え。空なら本物の Bedrock。dev で "mock" にすると Mock_Model を使う。
    model_mode: str = ""
    # 同期レスポンスで処理の完了を待つ上限の秒数（Sync_Timeout。要件 16.4 の初期値は 25 秒）
    sync_timeout_seconds: int = 25
    # Usage Plan の流量制限。上限を設定していない API_Client には 10 を適用する（要件 22.1）。
    rate_limit_per_second: int = 10
    rate_limit_burst: int = 20
    # 上限を個別に設定する API_Client の一覧（任意。既定は空）。あれば API_Client ごとに
    # Usage Plan と API キーを作る。含まれない API_Client は既定の Usage Plan（上の値）に従う。
    api_clients: tuple[ApiClientRateLimit, ...] = ()
    # 独自ドメインを使う場合の設定。どちらも空なら API Gateway の既定のドメインを使う。
    api_domain_name: str = ""
    api_certificate_arn: str = ""


ENV_CONFIGS: dict[str, EnvConfig] = {
    "dev": EnvConfig(name="dev", protect_data=False),
    "stg": EnvConfig(name="stg", protect_data=False),
    "prod": EnvConfig(name="prod", protect_data=True),
}


def get_env_config(env_name: str) -> EnvConfig:
    """環境名から設定値を返す。未知の環境名は ValueError にする。"""
    try:
        return ENV_CONFIGS[env_name]
    except KeyError:
        raise ValueError(f"未知の環境名です: {env_name}（有効: {', '.join(ENV_NAMES)}）") from None
