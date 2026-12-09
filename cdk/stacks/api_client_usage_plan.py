"""API_Client ごとの Usage Plan と API キーを作る構成要素（タスク 8.3）。

流量制限の仕組み（要件 22.1、22.3、22.7）:
- オーソライザーは認可の結果に流量キー（``usageIdentifierKey``）を載せて返す。
  API ソースが AUTHORIZER の REST API は、この値と同じ値の API キーを探し、
  そのキーが関連付けられた Usage Plan の rate_limit と burst_limit を適用する。
- トークンバケットは API キー（流量キー）ごとに独立している。ある API_Client が上限を
  超えても、ほかの API_Client のバケットは減らない（要件 22.7）。
- Usage Plan のスロットリングは Lambda 統合の前段で働く。上限を超えた要求は API ハンドラに
  届かないため、Generation_Job は作られない。API Gateway は 429（THROTTLED）を返し、
  整形は ``gateway_responses.py`` が行う。バケットの補充は秒単位なので、Retry-After は
  1 秒で足りる（要件 22.3）。
- 将来のプロジェクト単位の流量制限（requirements.md の「今後の検討事項」）にも、この
  構成要素を再利用できる。流量キーをプロジェクト識別子ごとに分け、キーごとに
  ``ApiClientUsagePlan`` を作ればよい。ただし、オーソライザー側で流量キーを決める変更が
  別に必要になる。初版では作らない。
"""

from aws_cdk import aws_apigateway as apigw
from constructs import Construct

# 1 秒あたりのリクエスト数の上限として設定できる範囲（要件 22.1）
RATE_LIMIT_MIN = 1
RATE_LIMIT_MAX = 1000


def validate_rate_limit(client_id: str, rate_limit: int) -> None:
    """上限が 1〜1,000 の範囲外なら ValueError にする（synth 時のエラー）。"""
    if not RATE_LIMIT_MIN <= rate_limit <= RATE_LIMIT_MAX:
        raise ValueError(
            f"API_Client {client_id} の 1 秒あたりの上限 {rate_limit} は範囲外です"
            f"（{RATE_LIMIT_MIN}〜{RATE_LIMIT_MAX}）"
        )


class ApiClientUsagePlan(Construct):
    """1 つの API_Client 用の Usage Plan と、流量キーを値にした API キー。"""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        api: apigw.RestApi,
        stage: apigw.Stage,
        client_id: str,
        usage_identifier_key: str,
        rate_limit: int,
        burst_limit: int,
    ) -> None:
        super().__init__(scope, construct_id)
        validate_rate_limit(client_id, rate_limit)
        if burst_limit < rate_limit:
            raise ValueError(
                f"API_Client {client_id} のバースト {burst_limit} は"
                f"上限 {rate_limit} 以上にしてください"
            )
        self.usage_plan = apigw.UsagePlan(
            self,
            "UsagePlan",
            name=f"{api.rest_api_name}-{client_id}",
            throttle=apigw.ThrottleSettings(rate_limit=rate_limit, burst_limit=burst_limit),
            api_stages=[apigw.UsagePlanPerApiStage(api=api, stage=stage)],
        )
        # API キーの値は流量キーと一致させる（一致しないと Usage Plan が適用されない）
        self.api_key = apigw.ApiKey(
            self,
            "ApiKey",
            api_key_name=f"{api.rest_api_name}-{client_id}",
            value=usage_identifier_key,
        )
        self.usage_plan.add_api_key(self.api_key)
