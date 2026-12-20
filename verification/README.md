# verification: Rails_App なしで Message_API を試す手順書

Verification_Toolkit の使い方を説明する（要件 26.11）。Rails_App を用意しなくても、Ruby のスクリプトだけで Message_API を呼び出して確かめられる。

Verification_Toolkit は次の 3 つでできている。

| 部品 | 場所 | 役割 |
|---|---|---|
| Mock_Model で起動する手段 | `verification/local/` | 外部の生成モデル（Bedrock）と Content_Policy（Guardrails）を呼ばず、あらかじめ決めた結果で Message_API をローカルに起動する。 |
| Sample_Client | `verification/sample_client/` | Message_API の各操作を呼ぶ Ruby のクラス。Rails_Job の呼び出し方の手本として読める。 |
| Test_Scenario と実行器 | `verification/scenarios/`、`verification/run_scenarios.rb` | 各操作の期待する応答を YAML で定め、実際の応答と突き合わせる。 |

Sample_Client と実行器は、Ruby の標準ライブラリだけを使う。gem のインストールは要らない。

**まずは [examples/](examples/README.md) を読む。** Rails のジョブにそのまま貼り付けられる、単純な Ruby の例（ユーザーストーリーごとに 1 ファイル）である。下の Sample_Client と `run_scenarios.rb` は、より完全な実装と網羅的な確認用として残している。

## 前提

| 用途 | 必要なもの |
|---|---|
| Sample_Client、`run_scenarios.rb` を実行する | Ruby 3 系 |
| Mock_Model でローカルに起動する | Python 3（`start_local.sh` が専用の venv を作り、moto などを入れる） |
| `start_local.sh` を `--no-sam` なしで使う | SAM CLI と Docker |

Mock_Model を使う実行は、外部のネットワーク接続と AWS の認証情報を必要としない（要件 26.9）。依存パッケージは、初回の venv 作成のときにだけ取得する。

## 1. Mock_Model でローカルに起動する

リポジトリのルートで、次のどちらかを実行する。

```
verification/local/start_local.sh            # moto + SAM Local（SAM CLI と Docker が必要）
verification/local/start_local.sh --no-sam   # moto + local_gateway.py（Docker 不要。CI 向け）
```

起動すると、別の端末で使う環境変数が表示される。ポートの既定は、API が 3000、moto が 5555 である（`API_PORT`、`MOTO_PORT` で変えられる）。

```
export MESSAGE_API_BASE_URL=http://127.0.0.1:3000
export MESSAGE_API_TOKEN=local-token-main
export TOKEN=local-token-main TOKEN_NO_PERMISSION=local-token-noperm TOKEN_OTHER=local-token-other
```

Ctrl+C か TERM で moto サーバと API が止まる。SAM Local の Lambda コンテナも、スクリプトが片づける。

### SAM Local の限界と `--skip-gateway`

SAM Local の API Gateway は、本物と次の点で違う。SAM の `GatewayResponses` を `template.yaml` に書いても、`sam local` は無視する（SAM CLI 1.166.2 で確かめた）。

- 認証ヘッダがない 401 の本文が `{"message":"Unauthorized"}` になり、CDK の GatewayResponse の共通エラー形式が使われない。
- 未登録のトークンでは、authorizer が `Exception("Unauthorized")` を投げると 502 になる（本物は 401 に変換する。この例外は API Gateway の契約どおりなので変えない）。
- 403 の本文も API Gateway の既定の形になる。

そのため、SAM Local に向ける実行では `--skip-gateway` を付ける。`auth_failure` のシナリオのうち、401 と 403 を期待するステップには `gateway: true` の印があり（[scenarios/SCHEMA.md](scenarios/SCHEMA.md)）、`--skip-gateway` はこれらを外して「除外: …」と件数を表示する。シナリオの数と一覧は変わらない（`--list` は 72 件）。

```
ruby verification/run_scenarios.rb --skip-gateway
```

除外した挙動は、別の方法で確かめる。401、403、429、400、413 の共通形式は `cdk/tests/test_gateway_responses.py` が CDK のテンプレートで確かめる。`--no-sam`（`local_gateway.py`）は 401 と 403 を CDK と同じ形式で返すので、全シナリオを実行できる。

`--no-sam` の `local_gateway.py` は、API Gateway の Usage Plan（429）、リクエストの検証（400、413）、タイムアウト（504）を再現しない。SAM Local も、403 の本文が API Gateway の既定の形になる。そのため、`--no-sam` と SAM Local では、シナリオの一部が実環境と一致しないことがある。詳しくは [local/README.md](local/README.md) の「実環境との差」を参照する。

## 2. 接続先と認証情報を指定する

Sample_Client と実行器は、接続先と認証情報を環境変数で受け取る。接続先を変えるだけで、Mock_Model の Message_API にも、実際の生成モデルを使う開発環境などにも、同じ Sample_Client と Test_Scenario を使える（要件 26.10）。

| 環境変数 | 使うもの | 内容 |
|---|---|---|
| `MESSAGE_API_BASE_URL` | Sample_Client、実行器 | 接続先の URL。例: `http://127.0.0.1:3000`、開発環境の API Gateway の URL。実行器は `--base-url` でも指定できる。 |
| `MESSAGE_API_TOKEN` | Sample_Client | `Authorization: Bearer` に付けるトークン。 |
| `TOKEN` | 実行器 | 正常に使える API_Client のトークン。すべての操作を許可されている。 |
| `TOKEN_NO_PERMISSION` | 実行器 | 認証はできるが、どの操作も許可されていない API_Client のトークン。403 の確認に使う。 |
| `TOKEN_OTHER` | 実行器 | `TOKEN` とは別の API_Client のトークン。すべての操作を許可されている。別の API_Client のデータが見えないことの確認に使う。 |

トークンは画面にもログにも出さない。実行器は、Authorization ヘッダを `***` に置き換えて表示する。

### ローカルの Mock_Model に向ける

`start_local.sh` が表示した値をそのまま使う。トークンはローカル専用のダミーで、`TOKEN`、`TOKEN_NO_PERMISSION`、`TOKEN_OTHER` の環境変数で変えられる。

### 実環境（開発環境など）に向ける

`verification/local/` は使わない。接続先とトークンだけを、実環境のものに変える。

```
export MESSAGE_API_BASE_URL=https://<開発環境の API の URL>
export MESSAGE_API_TOKEN=<API_Client のトークン>
export TOKEN=<同じトークン>
export TOKEN_NO_PERMISSION=<どの操作も許可されていない API_Client のトークン>
export TOKEN_OTHER=<別の API_Client のトークン>
```

実環境では、次の点に注意する。

- `TOKEN_NO_PERMISSION` と `TOKEN_OTHER` に当たる API_Client が実環境にない場合は、その環境変数を設定しない。使うステップが「未実行」になり、終了コードは 1 になる。必要なシナリオだけを `--only` で選ぶ。
- 名前に `mock` を含むシナリオは、入力に `[mock:...]` のしるしを埋め込み、Mock_Model の結果を引き出す。実際の生成モデルには効かないので、`--skip-mock` で外す。
- 実際の生成モデルを呼ぶと、生成の本文は実行ごとに変わる。本文を固定した値と比べるシナリオは、実環境では一致しないことがある。
- 実行器は、`owner_id` に実行ごとの乱数（`${RANDOM_ID}`）を入れる。実行後、その Owner_ID のデータは、削除のシナリオが消すものを除いて残る。実環境で実行するときは、後始末が必要かを確認する。

## 3. Sample_Client を使う

`verification/sample_client/message_api_client.rb` が Sample_Client の本体で、`example.rb` が使い方の例である。例では、Platform の一覧を取得し、生成、再生成、これまでに提示した文章の一覧の取得を順に行う。

```
MESSAGE_API_BASE_URL=http://127.0.0.1:3000 MESSAGE_API_TOKEN=local-token-main \
  ruby verification/sample_client/example.rb
```

自分のスクリプトからは、次のように呼ぶ。

```ruby
require_relative "verification/sample_client/message_api_client"

client = MessageApiClient.new # 接続先とトークンは環境変数から読む
response = client.generate(
  owner_id: "user-123",
  platform: "x",
  event_info: { event_ref: "event-1", event_name: "春の音楽祭", venue: "中央公園" },
  wait: true # 202（処理中）のとき、Job_ID で結果を待つ
)
puts response.status
puts response.candidates.map { |c| c["body"] }
```

### 呼べる操作

| 操作 | メソッド | エンドポイント |
|---|---|---|
| 稼働確認 | `health` | `GET /health` |
| Platform の一覧 | `platforms` | `GET /v1/platforms` |
| Style_Preset の一覧 | `style_presets` | `GET /v1/style-presets` |
| 生成（generate） | `generate` | `POST /v1/generation-jobs` |
| 生成（from_bullets） | `from_bullets` | `POST /v1/generation-jobs` |
| 校正（proofread） | `proofread` | `POST /v1/generation-jobs` |
| 再生成 | `regenerate` | `POST /v1/generation-jobs/{job_id}/regenerations` |
| Generation_Job の取得 | `get_job`、`wait_for_job` | `GET /v1/generation-jobs/{job_id}` |
| これまでに提示した文章の一覧 | `list_candidates`、`each_candidate_page` | `GET /v1/candidates` |
| Candidate の取得 | `get_candidate` | `GET /v1/candidates/{candidate_id}` |
| Owner_ID 単位の削除 | `delete_owner` | `DELETE /v1/owners/{owner_id}` |

### Rails_Job の手本になる点

- 認証は `Authorization: Bearer <token>` ヘッダで付ける。
- 依頼ごとに Idempotency_Key を採番する。省略すると UUID を使う。再試行では同じキーを使い回す。
- Correlation_ID は呼び出し側が渡せる。省略すると `sample-<uuid>` を使う。Rails では ActiveJob の `job_id` を渡すとよい。
- `retryable=true` のエラー（HTTP ステータス 429、503、504）は、`Retry-After` があればその秒数、なければ指数バックオフで待ち、同じ Idempotency_Key で再試行する（要件 26.4）。既定は最初の 1 回を含めて 4 回まで。
- `retryable=false` のエラー（400 系、409、422 など）は再試行しない。
- 応答は `status`、`body`、`error_code`、`retryable?`、`errors`、`candidates` などで読める。エラー応答は `error_code`、`message`、項目ごとの `errors` を表示できる。

採用・不採用は Rails_App 側の管理であり、Message_API には送らない。

## 4. Test_Scenario を実行する

`run_scenarios.rb` が `verification/scenarios/*.yaml` を読み、Message_API に実際に HTTP リクエストを送る。各ステップについて、実際の応答が期待する HTTP ステータス、Result_Envelope の主な項目、エラーコードと一致するかを判定し、一致しない項目を「期待」と「実際」の差分として表示する（要件 26.8）。

ローカルで起動した Mock_Model に対して、すべてのシナリオを実行する例を示す。

```
export MESSAGE_API_BASE_URL=http://127.0.0.1:3000
export TOKEN=local-token-main TOKEN_NO_PERMISSION=local-token-noperm TOKEN_OTHER=local-token-other
ruby verification/run_scenarios.rb
```

### オプション

| オプション | 内容 |
|---|---|
| `--base-url URL` | 接続先。既定は環境変数 `MESSAGE_API_BASE_URL`。 |
| `--dir DIR` | シナリオのディレクトリ。既定は `verification/scenarios/`。 |
| `--only PATTERN` | シナリオ名またはファイル名に `PATTERN`（部分一致）を含むものだけを実行する。 |
| `--skip-mock` | 名前に `mock` を含むシナリオを外す。実際の生成モデルに向けるときに使う。 |
| `--skip-gateway` | `gateway: true` の印があるステップ（API Gateway の 401・403 の応答に依存する）を外し、外した件数を表示する。SAM Local に向けるときに使う。 |
| `--skip-nondeterministic` | `real_model: skip` の印があるシナリオ（Mock_Model の決まった文面に依存する）を外し、外した名前を表示する。実際の生成モデルに向けるときに使う。 |
| `--list` | 実行せず、シナリオの一覧（ファイル、名前、操作、区分）を表示する。接続先は要らない。 |
| `--timeout SECONDS` | 1 リクエストの待ち時間。既定は 60 秒。 |
| `--verbose` | 成功したステップも、送ったリクエストと応答の要約を表示する。 |

### 終了コード

| コード | 意味 |
|---|---|
| 0 | すべてのシナリオが成功した。 |
| 1 | 失敗したシナリオか、未実行のステップがある。 |
| 2 | 接続先がない、YAML の形式の誤り、オプションの誤りなど、起動の設定に誤りがある。 |

### 実行例

特定のシナリオだけを実行する。

```
ruby verification/run_scenarios.rb --only generate_normal --verbose
```

一覧を確かめる。

```
ruby verification/run_scenarios.rb --list
```

実際の生成モデルを使う開発環境に向けて、Mock_Model のしるしを使うシナリオを外す。

```
MESSAGE_API_BASE_URL=https://<開発環境の API の URL> \
  ruby verification/run_scenarios.rb --skip-mock
```

成功すると、次のように表示される（例）。

```
接続先: http://127.0.0.1:3000
シナリオ: 72 件
[OK]  health_normal（01_health.yaml、getHealth、normal）
...
結果: 成功 72 件、失敗 0 件（ステップ ... 件のうち、失敗 0 件、未実行 0 件）
```

失敗すると、シナリオ名、ステップ、項目ごとの差分が表示される（例）。

```
[NG]  generate_normal（03_generate.yaml、createGenerationJob、normal）
    ステップ 1: NG
      送信: POST /v1/generation-jobs → HTTP 400 error_code=invalid_request message="..."
      差分 HTTP ステータス
        期待: 200
        実際: 400
```

### 実行器とシナリオ自体の確認

実行器の単体テストと Sample_Client の単体テストは、Message_API に接続せずに動く。

```
ruby verification/test/run_scenarios_test.rb
ruby -Itest verification/sample_client/test/message_api_client_test.rb
```

実行できる Message_API がなくても、シナリオの形式と OpenAPI との整合を確かめられる。

```
pytest tests/unit/test_scenarios_static.py
```

## Test_Scenario の一覧とエンドポイントの対応

各ファイルは、次の区分のシナリオを、操作ごとに少なくとも 1 件ずつ含む（要件 26.7）。形式は [scenarios/SCHEMA.md](scenarios/SCHEMA.md) を参照。

| 区分（`category`） | 内容 |
|---|---|
| `normal` | 正常な応答 |
| `invalid_input` | 入力の検証の失敗 |
| `idempotent_retry` | 冪等な再送（GET では同じ操作の繰り返し） |
| `auth_failure` | 認証の失敗 |
| `behavior` | 上の 4 つに入らない、操作に固有の挙動（Mock_Model のしるし、別の API_Client のデータの隔離など） |

| ファイル | operationId | エンドポイント |
|---|---|---|
| `01_health.yaml` | `getHealth` | `GET /health` |
| `02_catalog.yaml` | `listPlatforms`、`listStylePresets` | `GET /v1/platforms`、`GET /v1/style-presets` |
| `03_generate.yaml` | `createGenerationJob`（generate） | `POST /v1/generation-jobs` |
| `04_from_bullets_and_proofread.yaml` | `createGenerationJob`（from_bullets、proofread） | `POST /v1/generation-jobs` |
| `05_regenerate.yaml` | `createRegeneration` | `POST /v1/generation-jobs/{job_id}/regenerations` |
| `06_get_job.yaml` | `getGenerationJob` | `GET /v1/generation-jobs/{job_id}` |
| `07_candidates.yaml` | `searchCandidates`、`getCandidate` | `GET /v1/candidates`、`GET /v1/candidates/{candidate_id}` |
| `08_delete_owner.yaml` | `deleteOwnerData` | `DELETE /v1/owners/{owner_id}` |

`GET /health` は認証が要らないので、認証の失敗のシナリオはない。代わりに、不正なトークンを付けても 200 を返すことを確かめるシナリオがある。

### Mock_Model のしるし

Mock_Model は、入力に埋め込んだしるしで結果を切り替える（要件 26.6）。シナリオでは、イベント名、Bullet_Points、Draft_Message などに埋め込む。

| しるし | 再現する結果 |
|---|---|
| なし | 生成の成功 |
| `[mock:too_long]` | 文字数の上限を超える本文 |
| `[mock:duplicate]` | これまでの案と同じ本文 |
| `[mock:policy_violation]` | Content_Policy 違反 |
| `[mock:unavailable]` | 生成モデルの一時的な障害 |
| `[mock:timeout]`、`[mock:timeout:5]` | 生成モデルの応答の遅れ（待つ秒数は既定 30 秒） |

## 継続的インテグレーション

Mock_Model を使う Test_Scenario は、外部のネットワーク接続なしで実行できる（要件 26.12）。CI では、`verification/local/start_local.sh --no-sam` で起動して、`ruby verification/run_scenarios.rb` を実行し、終了コードで合否を判定する。CI の設定はタスク 12.6 で整える。

## 実 Bedrock のスモークテスト

Mock_Model ではなく、実際の Bedrock（既定は `amazon.nova-lite-v1:0`、東京）を数回呼んで、JSON の解析、イベント名・箇条書きの反映、文字数、校正の変更一覧の整合を確かめる（タスク 13.2）。通常の `pytest` と CI では実行されず、skip の理由が出る。

```sh
MESSAGE_API_SMOKE=1 .venv/bin/pytest tests/smoke -m smoke -s
```

AWS 認証情報（default プロファイルなど）が必要。モデルを変えるときは `MESSAGE_API_SMOKE_MODEL_ID` を指定する。1 回の実行で Bedrock を十数回呼ぶ（少額）。

## デプロイ済み環境に対する実行

CDK でデプロイした環境（本物の API Gateway、Lambda、DynamoDB、Bedrock）に、`run_scenarios.rb` と `examples/` を向ける手順（タスク 14.8）。dev 環境を例にする。

### 1. テスト用の API_Client を登録する（初回だけ）

`verification/local/moto_server.py` が入れる 3 件と同じ構成にする。保持期間 365 日、流量上限 10 件/秒、日次上限 1,000 件は、`register` の既定値のままでよい。

| 環境変数 | client_id（dev の例） | 許可する操作 |
|---|---|---|
| `TOKEN`（`MESSAGE_API_TOKEN` も同じ値） | `dev-e2e-main` | 全 7 操作 |
| `TOKEN_NO_PERMISSION` | `dev-e2e-noperm` | なし（403 のシナリオ用） |
| `TOKEN_OTHER` | `dev-e2e-other` | 全 7 操作（他の API_Client のデータが見えないことの確認用） |

```sh
export PYTHONPATH=src
.venv/bin/python cdk/scripts/manage_clients.py --env dev register --client-id dev-e2e-main
.venv/bin/python cdk/scripts/manage_clients.py --env dev grant --client-id dev-e2e-main \
  --operations platforms:read style_presets:read jobs:create jobs:regenerate jobs:read candidates:read owners:delete
# dev-e2e-noperm は register だけ。dev-e2e-other は main と同じく register と grant
```

- `manage_clients.py` は boto3 と `message_api` を使うので、プロジェクトの `.venv` で `PYTHONPATH=src` を付けて実行する。
- `--operations` には操作名を空白区切りの別々の引数で渡す（1 つの引用符で囲むと「未知の操作」になる）。
- **API キーも `register` が作る。** REST API の API キーの取得元が `AUTHORIZER` なので、`register` が出す `usage_identifier_key` と同じ値の API キーを Usage Plan `message-api-<env>` に関連付けないと、全操作が 403 になる。`register` は、API キー（名前 `message-api-<env>-<client-id>`）の作成と関連付けまで行う。冪等で、再実行しても増えない。API キーが無い登録済みの API_Client（2026-12-12 の最初の実行で、`register` が API キーを作らなかった時点のもの）には、次を実行する。トークンも API キーの値も表示しない。
```sh
export PYTHONPATH=src
.venv/bin/python cdk/scripts/manage_clients.py --env dev ensure-api-key --client-id dev-e2e-main
```
  `dev-e2e-main`、`dev-e2e-noperm`、`dev-e2e-other` の API キーは、2026-12-12 に手作業で作って関連付けた。以後は `register` が行う。

### 2. トークンの置き場所

トークンは `register` の出力にしか出ず、再表示できない。出力を端末やログに残さず、git 管理外の `verification/.dev-tokens.env`（`.gitignore` 済み、`chmod 600`）に次の 1 行で保存する。値はこの手順書にもコミットにも書かない。

```sh
export MESSAGE_API_TOKEN=... TOKEN=... TOKEN_NO_PERMISSION=... TOKEN_OTHER=...
```

なくした場合は `manage_clients.py reissue` で発行し直し、古いトークンを `revoke-token` で失効させる。

### 3. 実行する

```sh
source verification/.dev-tokens.env
export MESSAGE_API_BASE_URL=https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/dev   # 末尾の / は付けない
curl -s "$MESSAGE_API_BASE_URL/health"
ruby verification/run_scenarios.rb --skip-mock --skip-nondeterministic
ruby verification/examples/01_generate.rb      # 02〜07 も同じ
```

- `--skip-mock`: 名前に `mock` を含むシナリオ（入力の `[mock:...]` で Mock_Model の結果を引き出すもの）を外す。実モデルには効かないので、必ず付ける。
- `--skip-nondeterministic`: `real_model: skip` の印があるシナリオ（`proofread_normal`、`proofread_no_change`。校正後の本文と変更一覧を固定値で比べる）を外す。外した名前は標準エラーに出る。Mock_Model に向けた実行では付けない（付けなければ印のあるシナリオも実行する）。
- `--skip-gateway` は付けない。本物の API Gateway なので、401・403 の共通形式もここで確かめられる。
- 流量上限（10 件/秒、バースト 20）: 実行器はリクエストを順に 1 件ずつ送り、1 件あたり 0.1〜数秒かかるため、上限には当たらない。日次上限（1,000 件）は 1 回の全シナリオ実行で約 50 件の Generation_Job を作るので、1 日に十数回までにする。

### 4. 後始末

シナリオは実行ごとに乱数の `owner_id` を使い、Job と Candidate が残る。テストの API_Client（`dev-e2e-*`）の Owner を DynamoDB から列挙し、それぞれ `DELETE /v1/owners/{owner_id}` を、データを作った API_Client のトークンで呼ぶ。物理削除は削除ワーカー（1 時間ごと）が行う。すぐ消したいときは `aws lambda invoke --function-name message-api-<env>-deletion-worker` で起動する。`IDEM` の項目（Idempotency_Key の記録）は Owner 単位ではないため残り、TTL（48 時間）で消える。API_Client の登録と API キーは次回のために残す。

## 動作確認の記録

### 2026-12-09: ローカル（`--no-sam`、Mock_Model）での総合確認（タスク 14.4）

環境: macOS（arm64）、Ruby 4.0.10、Python 3.14。`verification/local/build`、`moto.log`、`.aws-sam` を消した状態から始めた（`.venv` は残した）。

| 手順 | コマンド | 結果 | 所要時間 |
|---|---|---|---|
| 起動 | `verification/local/start_local.sh --no-sam` | moto（5555）と local_gateway（3000）が起動し、`GET /health` が 200（`status=ok`） | 約 5 秒（venv 作成済みの場合） |
| 実行器の単体テスト | `ruby verification/test/run_scenarios_test.rb` | 11 件成功、失敗 0 件 | 0.04 秒 |
| Sample_Client の単体テスト | `ruby -Itest verification/sample_client/test/message_api_client_test.rb` | 18 件成功、失敗 0 件 | 0.002 秒 |
| シナリオの静的検査 | `.venv/bin/python -m pytest tests/unit/test_scenarios_static.py` | 655 件成功 | 0.4 秒 |
| Sample_Client の例 | `ruby verification/sample_client/example.rb` | 終了コード 0（platforms、generate、regenerate、候補の一覧） | 0.4 秒 |
| Sample_Client の全操作 | `ruby verification/sample_client/check_all_operations.rb` | 14 件成功、失敗 0 件 | 約 1 秒 |
| 全シナリオ | `ruby verification/run_scenarios.rb` | 成功 72 件、失敗 0 件（ステップ 146 件、未実行 0 件）、終了コード 0 | 約 3.4 秒 |
| `--skip-mock` | `ruby verification/run_scenarios.rb --skip-mock` | 成功 66 件、失敗 0 件 | 約 3 秒 |

`check_all_operations.rb` は、health、platforms、style_presets、generate、from_bullets、proofread、regenerate、Job の取得、候補の検索（ページ送り）、候補の取得、Owner_ID の削除を順に呼ぶ。次の確認も含む。

- 同じ Idempotency_Key と同じ依頼本文で generate を再送すると、同じ候補が返る。なお、Correlation_ID だけを変えて同じキーで再送すると 409（`idempotency_key_conflict`）になる。再送では本文を変えない。
- `[mock:unavailable]` で 503（`model_unavailable`、`retryable=true`）になり、Sample_Client は同じキーで最大試行回数（この確認では 3 回）まで送って、待ち時間は 1.0 秒、2.0 秒になる。
- `retryable=false` の 400 は再試行せず、1 回で返す。
- Owner_ID の削除は 202 で受け付けられ、直後の検索結果が空になる。

実行器のオプション:

- `--only generate_normal --verbose`: 2 件を実行し、成功したステップの送信内容も表示した。
- `--list`: 接続先なしで一覧を表示した。
- 一致するシナリオがない `--only`、不正なオプション: 終了コード 2。

意図的に壊した場合:

| 状況 | 終了コード | 出力 |
|---|---|---|
| 接続先のポートが誤り | 2 | 「接続先 … に接続できません」の 1 行。全シナリオ分の接続エラーは出さない |
| 接続先が URL ではない | 2 | 「接続先は http:// か https:// で始まる URL にしてください」 |
| `TOKEN` が誤り | 1 | 401 の `error_code`、`message`、「認証・認可に失敗しています」のヒント、項目ごとの差分 |
| `TOKEN_OTHER` が未設定 | 1 | 起動時の注意と、該当ステップの「未実行」 |
| `MESSAGE_API_TOKEN` が未設定、または接続先が誤りで `example.rb` を実行 | 2 | 原因と設定すべき環境変数の 2 行（スタックトレースは出さない） |

この確認で `verification/` を直した点:

- `run_scenarios.rb`: 接続先が URL でないときに `NoMethodError` が出ていたのを、設定の誤り（終了コード 2）にした。接続できない接続先は、最初に 1 回だけ確かめて終了コード 2 にした。期待しない 401・403 のときに、トークンを確かめるヒントを出すようにした。
- `message_api_client.rb`: 検索結果（`items`）を読む `Response#items` を足した。`candidates` は Result_Envelope の候補用で、検索結果には使えない。
- `example.rb`: トークンの未設定や接続の失敗で、スタックトレースではなく原因を出すようにした。
- `start_local.sh`: 端末を閉じたとき（SIGHUP）にも moto と API を止めるようにした。以前は、端末の閉じ方によって moto と API が残ることがあった。
- `sample_client/check_all_operations.rb`: 全操作の確認として新しく追加した。

`pytest tests/unit/test_scenarios_static.py` は、プロジェクトの `.venv`（`pip install -e ".[dev]"` などで開発用の依存を入れたもの）で実行する。`verification/local/.venv` には pytest も hypothesis も入っていない。

SAM Local（`start_local.sh`、`--no-sam` なし）: この日は Docker のデーモンが動いていなかったため、実行していない。次の 2026-12-11 の記録で確かめた。

### 2026-12-11: SAM Local での確認と `--skip-gateway`（タスク 14.6）

環境: macOS（arm64）、SAM CLI 1.166.2、Docker Desktop。

- SAM Local（`start_local.sh`）に `--skip-gateway` なしで実行したところ、`auth_failure` の 11 シナリオが失敗した（成功 61、失敗 11）。原因は上の「SAM Local の限界」。`GatewayResponses` を `template.yaml` に書いて試したが、`sam local` は無視した（401 の本文は `{"message":"Unauthorized"}` のまま）。
- SAM Local に `--skip-gateway` 付きで実行: 成功 62 件、失敗 0 件、除外はステップ 32 件（シナリオ 10 件は全ステップが対象。`delete_owner_auth_failure` は 401・403 のステップだけを外し、前後の 2 ステップは実行した）。
- `--no-sam`（`local_gateway.py`）で全シナリオを実行: 成功 72 件、失敗 0 件。
- 停止は `pkill -TERM` で行い、Lambda のコンテナ、ポート 3000 と 5555 が残らないことを確かめた。


### 2026-12-12: デプロイ済みの dev 環境での確認（タスク 14.8）
環境: dev（東京、API Gateway REST、Lambda、DynamoDB `message-api-dev`、Bedrock `amazon.nova-lite-v1:0`）。手順は上の「デプロイ済み環境に対する実行」。

- `/health`: 200。
- 最初の実行で全操作が 403 になった。`register` が API キーを作らなかったため。API キーを手作業で作って Usage Plan に関連付けて解消した。この手順は `manage_clients.py` の `register` と `ensure-api-key` に取り込んだ（タスク 14.10）。
- `--skip-mock --skip-nondeterministic`: 5 回実行した。最初の 3 回は `proofread_no_change` に印を付ける前で 65 件、成功 64・65・63 件。印を付けた後の 2 回は 64 件で、どちらも成功 63 件、失敗 1 件。印の対象を除く失敗は 1 回あたり 0〜1 件で、失敗したシナリオは毎回違った。どれも、そのシナリオの最初の生成で実モデルの出力が想定どおりでなかったもので、内訳は次のとおり。
  - 500 `internal_error`「モデルの出力が不正です」: JSON を解析できず、やり直しも失敗した。モデルを呼んだ要求 307 件のうち 7 件（約 2%）。解析の失敗そのものは 44 回あり、多くは 2 回目で回復した。
  - 422 `length_limit_unmet`: 文字数の上限以下の案が得られなかった。307 件のうち 2 件。
- `--skip-mock` だけ（66 件）: 上に加えて `proofread_normal` と `proofread_no_change` が失敗する。実モデルは、校正で文末に感嘆符や絵文字を足すなど、固定値とは違う本文を返すため。この 2 件に `real_model: skip` の印を付けた。
- 401・403 の共通形式: 本物の API Gateway は `job_id: null` と `errors: []` を返す。シナリオの `{exists: false}` は OpenAPI と SCHEMA.md の定めに反していたので `null` に直した。あわせて、`local_gateway.py` の 401・403 の本文にも `job_id` と `errors` を足した。
- `examples/01〜07`: すべて成功した。01・02・04 の候補は案ごとに文面が違った。02 では箇条書きの反映の判定が `not_reflected` になった。03 の校正では、全角スペースの削除のほかに、絵文字と文を足す変更（`style`）が入った。06 の再送は同じ Job_ID を返し、07 の削除後は履歴が 0 件になった。
- Bedrock が呼ばれた根拠: DynamoDB の Job に `model_id: amazon.nova-lite-v1:0` と `template_version: sns-post-v1` が記録されている。CloudWatch のメトリクス `MessageApi/dev` に `ModelInvocationCount` と `InputTokens` がある。`bedrock_model` のログに解析の失敗が記録されている（Mock_Model では起きない）。
- 応答時間（生成が成功した要求 298 件、Lambda の `duration_ms`）: 中央値 0.88 秒、95 パーセンタイル 2.0 秒、最大 5.5 秒。`curl` で `generate`（3 案）を 8 回計測すると 0.85〜1.30 秒だった。Sync_Timeout の 25 秒に対して、最大値でも 19 秒以上の余裕がある。
- 後始末: `dev-e2e-*` の Owner（延べ 244 件）に `DELETE /v1/owners/{owner_id}` を送り（すべて 202）、削除ワーカーを手動で起動して物理削除した。Owner 配下の Job と Candidate は 0 件になった。`IDEM` の項目は TTL（48 時間）で消える。API_Client と API キーは残した。
- Mock 実行（`start_local.sh --no-sam`、オプションなし）: 成功 72 件、失敗 0 件。
