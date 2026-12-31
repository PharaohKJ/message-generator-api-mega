# cdk
AWS CDK（Python）の定義を置くディレクトリ。依存は `requirements.txt` に分けてある。

- `app.py`: エントリポイント。環境名はコンテキストで渡す（既定は dev）。
- `config.py`: dev / stg / prod ごとの設定値。環境差はここだけに置く。
- `stacks/data_stack.py`: DynamoDB 単一テーブルと KMS キー。Project、Event、Info、Document、Tag の索引、Job、Candidate を、同じテーブルに置く（キーの設計は `.kiro/specs/message-generator-api/design.md`）。
- `stacks/compute_stack.py`: Lambda と API Gateway。`OPERATIONS`（メソッドとパスの 38 組。`/health` と `/v1` の 37 経路）から、API Gateway のリソースとメソッドを作る。OpenAPI の `paths` と、`message_api.domain.api_client.ROUTES` と一致することを、テストで確かめている。
- `scripts/`: 運用のコマンド（`manage_clients.py`、`verify_model_access.py`、`purge_legacy_items.py`）。
- `tests/`: CDK のアサーションテスト。ルートの pytest は拾わないため、`cd cdk && ../.venv/bin/python -m pytest tests` で実行する。

## 使い方
- テンプレートの生成: `cd cdk && ../.venv/bin/python app.py`（`cdk synth -c env=prod` も可。cdk CLI が必要）

## 構成（スタック）

- `message-api-<env>-data`: DynamoDB と KMS キー
- `message-api-<env>-config`: KMS、Secrets Manager、SSM パラメータ
- `message-api-<env>-observability`: ロググループ、保存クエリ、メトリクスフィルター
- `message-api-<env>-compute`: Lambda 4 つ（API ハンドラ、オーソライザー、削除ワーカー、停滞 Job の回収ワーカー）、2 つのワーカーの定期起動（回収ワーカーは `rate(5 minutes)`）、API Gateway のリージョン REST API、Usage Plan
  - Lambda のエントリーポイント: `message_api.api.handler.lambda_handler`、`message_api.api.authorizer.lambda_handler`、`message_api.workers.deletion_worker.lambda_handler`、`message_api.workers.stale_job_reaper.lambda_handler`
  - aws-lambda-powertools は AWS 公開の Lambda 層（SSM パラメータ `/aws/service/powertools/python/x86_64/python3.12/latest`）を使う。boto3 は Lambda に同梱されている。

## オーソライザーのキャッシュ
オーソライザーは、リクエストごとの許可を、呼ばれた経路 1 つだけについて判定して返す（部分的な権限の API_Client が、許可した操作を拒否されないようにするため）。キャッシュ（60 秒）のキーは、トークンに加えて `context.httpMethod` と `context.resourcePath` にしている（`compute_stack.py` の `IdentitySource`）。同じトークンでも、経路ごとにオーソライザーが呼ばれるので、呼び出しは増える。
`context.resourcePath` を `IdentitySource` に使えることは、AWS 上で確かめていない【要確認】。dev に初めてデプロイしたときに確かめる。通らないときは `context.path` に変える。この 3 つを `IdentitySource` から外してはならない。キャッシュのキーがトークンだけになると、上位の経路の Allow（例 `GET /v1/projects/*`）が配下の経路にも一致する。API 側も、オーソライザーの context の許可した操作の一覧にない操作を 403 にして、同じ判定を重ねている。
## 旧いデータの削除
2.0.0 の前に作った Job と Candidate は、キーの形が違うので読めない。新しいコードを dev にデプロイする前に、`scripts/purge_legacy_items.py --env dev --dry-run` で件数を見て、`--dry-run` を外して削除する。`dev` だけを受け付ける。手順は [OPERATION.md](../OPERATION.md) の「旧い構造のデータを dev から消す」。
## デプロイ前の手順
提供者向けの通しの手順（クォータ、ブートストラップ、デプロイ、利用者の登録、運用）は、リポジトリ直下の [OPERATION.md](../OPERATION.md) にある。ここには、CDK の構成に関わる補足だけを残す。
1. **統合タイムアウトのクォータ引き上げ**: API Gateway の統合タイムアウトは既定で 29 秒が上限。このスタックは 60 秒を設定するため、デプロイ前に東京リージョンで引き上げの承認を得る。承認前にデプロイすると、メソッドの作成が失敗する。申請の手順は [OPERATION.md](../OPERATION.md) の「クォータを引き上げる」。
2. **Bedrock のモデルアクセス有効化**: 東京リージョンで、`config.py` の `model_id` のモデルへのアクセスを有効にする。推論プロファイル（`apac.*` など）を使う場合は、`compute_stack.py` の Bedrock 権限にそのプロファイルの ARN を追加する。
3. **API_Client の登録**: `scripts/manage_clients.py` で登録・権限・上限・認証情報の再発行と失効を行う（コマンドの流れは [OPERATION.md](../OPERATION.md) の運用編「利用者を登録する」）。仕組みは次のとおり。
   1. `register` が API_Client のトークンの SHA-256 ハッシュと、流量キー（`usageIdentifierKey`）を DynamoDB に登録する。許可する操作は空で作られるので、`grant` で足す。
   2. REST API の API キーの取得元は `AUTHORIZER` なので、流量キーと同じ値の API キーを作って Usage Plan に関連付けないと、全操作が 403 になる。API キーの値が流量キーと一致しないと、Usage Plan は適用されない。**`register` が、この API キー（名前 `message-api-<env>-<client-id>`、値＝流量キー、有効）の作成と、既定の Usage Plan（`message-api-<env>`）への関連付けまで行う。** API キーの値は 20 文字以上でなければならない（`register_client` が生成する流量キーは 32 文字）。
   3. すでに登録済みで API キーだけ無い API_Client には、`ensure-api-key --client-id <ID>` を使う。DynamoDB の登録から流量キーを読んで、API キーと関連付けを作る。`register` も `ensure-api-key` も冪等で、同じ流量キーの API キーが既にあれば何もしない（同じ値のキーが、どの Usage Plan にも関連付いていないときだけ、既定の Usage Plan に関連付ける）。`ensure-api-key` はトークンも API キーの値も表示しない。
   4. 流量キーとトークンは `register` の出力に 1 回だけ出る。API_Client の識別子とともに安全な場所に記録する。再表示はできない前提で扱う。 利用者に伝える接続先 URL（`endpoint_url`）も、`register` と `reissue` がトークンと並べて表示する。URL だけ知りたいときは `manage_clients.py --env <env> endpoint` を使う。
   5. 上限の扱いは次のどちらかにする（CDK でできる範囲と運用に任せる範囲）。
      - **既定の上限を使う**: スタックが作る既定の Usage Plan（`message-api-<env>`、`EnvConfig` の `rate_limit_per_second`=10、`rate_limit_burst`=20）に、その流量キーを値にした API キーを関連付ける。`register` と `ensure-api-key` がこれを行う。
      - **API_Client ごとに上限を変える**: `EnvConfig.api_clients` に `ApiClientRateLimit(client_id, usage_identifier_key, rate_limit_per_second, burst_limit)` を追加してデプロイする。CDK が API_Client 用の Usage Plan と API キー（名前 `message-api-<env>-<client-id>`、値＝流量キー）を作ってステージに関連付ける。上限は 1〜1,000 で、範囲外なら synth がエラーになる。`burst_limit` を省略すると上限の 2 倍になる。流量キーは設定ファイルに平文で置く値になるため、コードの管理先のアクセス権に注意する。流量キーは `register` が生成する値なので、先に `register` してから設定に写すことになる。`register` は既定の Usage Plan に同じ値の API キーを作るため、そのままデプロイすると、CDK が同じ値の API キーをもう 1 つ作ろうとして失敗する可能性がある【要確認: 実環境では未検証】。上限を個別に設定する API_Client では、デプロイの前に、`register` が作った API キー（名前 `message-api-<env>-<client-id>`）を `aws apigateway delete-api-key` で消す。デプロイ後の `ensure-api-key` は、CDK が作った API キーを見つけて何もしない。
   6. 上限を超えた要求は Lambda の前段で 429（`rate_limit_exceeded`、`Retry-After: 1`）になり、Generation_Job は作られない。流量キーごとにバケットが独立するので、ほかの API_Client には影響しない。`/health` は API キー不要で、対象外。
   7. プロジェクト単位の流量制限は初版では作らない。将来は流量キーをプロジェクト識別子ごとに分けて、同じ `ApiClientUsagePlan` を使える。
4. 独自ドメインを使う場合は、`EnvConfig` の `api_domain_name` と `api_certificate_arn`（東京リージョンの ACM 証明書）を設定する。ドメインには TLS 1.2 以上のセキュリティポリシーを付ける。ドメインを使わない場合、API Gateway の既定のエンドポイントは HTTPS のみだが、TLS の最低バージョンは指定できない。

## 環境と構成の管理（要件 24.2〜24.8）
- **1 つの定義から 3 環境**: すべての AWS リソースは `app.py` の `build_app(env)` と `stacks/` に書く。環境ごとの差は環境名と `config.py` の `EnvConfig` の値だけで、同じ手順で構築・更新する（`cdk deploy --all -c env=dev|stg|prod`）。未知の環境名はエラーになる。
- **秘密情報**: 認証情報、署名用シークレットなどの値は、コード、構成の定義、`EnvConfig` のいずれにも書かない。Secrets Manager のシークレットは自動生成のプレースホルダーで作り、実値はデプロイ後に運用者が設定する。Lambda には値ではなくシークレットの ARN（`CLIENT_CREDENTIALS_SECRET_ARN`）だけを環境変数で渡し、実行時に読み込む。
- **モデル識別子の変更（要件 24.4）**: `EnvConfig.model_id` を変えて適用する。SSM の `/message-api/<env>/model/id` と Lambda の `MESSAGE_API_MODEL_ID` が同時に更新され、適用後に作る Generation_Job から新しい識別子を使う。
- **複数 AZ（要件 24.5）【要確認】**: Lambda、API Gateway、DynamoDB、SSM、Secrets Manager はマネージドで複数 AZ にまたがる。Lambda は VPC に入れない（VPC、サブネット、NAT を作らない）ので、1 つの AZ が停止しても残りの AZ で処理を続けられる。「停止の発生から 5 分を過ぎた後」の受け付けと、停止前に保存した Job と Candidate の取得が条件になっている。この 5 分の値と、AZ 停止の実地確認（障害注入など）は未確定で、確認が必要。
- **起動時の読み込み失敗（要件 24.6）**: API ハンドラは初期化時に `message_api.api.bootstrap.bootstrap` で SSM の設定とシークレットを読み込む。読み込めなければ、ヘルスチェックを除くリクエストは 503、ヘルスチェックも 503 になり、読み込めなかった項目の名前（値は含めない）をログに記録する。
- **停滞 Job の回収（要件 24.8）**: 回収ワーカー（`message_api.workers.stale_job_reaper`）が 5 分ごとに、processing または queued のまま `SYNC_TIMEOUT_SECONDS` を過ぎた Job を failed（`timeout`、`retryable=true`）にする。初版は DynamoDB の Scan で探す（規模が増えたら GSI に置き換える）。

## デプロイ
1. 変更を確認する: `cd cdk && ../.venv/bin/python -m pytest tests`、ルートで `pytest`。
2. モデル識別子を変えるときは、適用の**前に** `python scripts/verify_model_access.py --env <env> --model-id <新しい識別子>` を実行する（AWS の認証情報と Bedrock の権限がある環境でだけ動かす。`--dry-run` は引数の検査だけ）。失敗したら、適用せずに `EnvConfig.model_id` を前の値に戻す。適用後にも `--env <env>` で再度確かめる。
3. 適用する: `cdk deploy --all -c env=<env>`。

### ロールバックの方針（要件 24.7）
- 適用が途中で失敗したときは、CloudFormation が自動でスタックを直前の状態にロールバックする。`--no-rollback` は使わない。失敗の原因は `cdk deploy` の出力と CloudFormation のイベントに出る。
- 適用後に新しいモデル識別子を呼べないと分かったときは、`verify_model_access.py` が非ゼロで終了する。`EnvConfig.model_id` を前の値に戻して再適用する。
- Lambda の CodeDeploy による段階的デプロイは、初版では過剰なので使わない。
- **終了保護**: `EnvConfig.protect_data` が真の環境（prod）では、スタックの `termination_protection` を有効にする。誤ってスタックを削除できない。DynamoDB の削除保護とリソースの保持（RETAIN）も同じ設定に従う。
