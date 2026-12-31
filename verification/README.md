# verification: Rails_App なしで Message_API を試す手順書

Verification_Toolkit の使い方を説明する。Rails_App を用意しなくても、Ruby のスクリプトだけで Message_API を呼び出して確かめられる。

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

Mock_Model を使う実行は、外部のネットワーク接続と AWS の認証情報を必要としない。依存パッケージは、初回の venv 作成のときにだけ取得する。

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
export MESSAGE_API_OWNER_ID=user-123
export TOKEN=local-token-main TOKEN_OTHER=local-token-other
```

Ctrl+C か TERM で moto サーバと API が止まる。SAM Local の Lambda コンテナも、スクリプトが片づける。

### SAM Local の限界と `--skip-gateway`

SAM Local の API Gateway は、本物と次の点で違う。SAM の `GatewayResponses` を `template.yaml` に書いても、`sam local` は無視する（SAM CLI 1.166.2 で確かめた）。

- 認証ヘッダがない 401 の本文が `{"message":"Unauthorized"}` になり、CDK の GatewayResponse の共通エラー形式が使われない。
- 未登録のトークンでは、authorizer が `Exception("Unauthorized")` を投げると 502 になる（本物は 401 に変換する。この例外は API Gateway の契約どおりなので変えない）。

そのため、SAM Local に向ける実行では `--skip-gateway` を付ける。`auth_failure` のシナリオのうち、401 を期待するステップには `gateway: true` の印があり（[scenarios/SCHEMA.md](scenarios/SCHEMA.md)）、`--skip-gateway` はこれらを外して「除外: …」と件数を表示する。シナリオの数と一覧は変わらない（`--list` は 231 件）。

```
ruby verification/run_scenarios.rb --skip-gateway
```

除外した挙動は、別の方法で確かめる。401、403、429、400、413 の共通形式は `cdk/tests/test_gateway_responses.py` が CDK のテンプレートで確かめる。`--no-sam`（`local_gateway.py`）は 401 を CDK と同じ形式で返すので、全シナリオを実行できる。

`--no-sam` の `local_gateway.py` は、API Gateway の Usage Plan（429）、リクエストの検証（400、413）、タイムアウト（504）を再現しない。そのため、`--no-sam` と SAM Local では、シナリオの一部が実環境と一致しないことがある。詳しくは [local/README.md](local/README.md) の「実環境との差」を参照する。

## 2. 接続先と認証情報を指定する

Sample_Client と実行器は、接続先と認証情報を環境変数で受け取る。接続先を変えるだけで、Mock_Model の Message_API にも、実際の生成モデルを使う開発環境などにも、同じ Sample_Client と Test_Scenario を使える。

| 環境変数 | 使うもの | 内容 |
|---|---|---|
| `MESSAGE_API_BASE_URL` | Sample_Client、実行器 | 接続先の URL。例: `http://127.0.0.1:3000`、開発環境の API Gateway の URL。実行器は `--base-url` でも指定できる。 |
| `MESSAGE_API_TOKEN` | Sample_Client | `Authorization: Bearer` に付けるトークン。 |
| `MESSAGE_API_OWNER_ID` | Sample_Client、examples | Owner（Rails_App の利用者）の ID。すべての `/v1` の操作にクエリ `owner_id` で付く。 |
| `TOKEN` | 実行器 | 正常に使える API_Client のトークン。操作ごとの許可はないので、どの操作も呼べる。 |
| `TOKEN_OTHER` | 実行器 | `TOKEN` とは別の API_Client のトークン。`TOKEN` の API_Client のデータを読めない・書けない・消せないこと（認可の失敗）の確認に使う。 |

トークンは画面にもログにも出さない。実行器は、Authorization ヘッダを `***` に置き換えて表示する。

### ローカルの Mock_Model に向ける

`start_local.sh` が表示した値をそのまま使う。トークンはローカル専用のダミーで、`TOKEN`、`TOKEN_OTHER` の環境変数で変えられる。

### 実環境（開発環境など）に向ける

`verification/local/` は使わない。接続先とトークンだけを、実環境のものに変える。

```
export MESSAGE_API_BASE_URL=https://<開発環境の API の URL>
export MESSAGE_API_TOKEN=<API_Client のトークン>
export TOKEN=<同じトークン>
export TOKEN_OTHER=<別の API_Client のトークン>
```

実環境では、次の点に注意する。

- `TOKEN_OTHER` に当たる API_Client が実環境にない場合は、その環境変数を設定しない。使うステップが「未実行」になり、終了コードは 1 になる。必要なシナリオだけを `--only` で選ぶ。
- 名前に `mock` を含むシナリオは、入力に `[mock:...]` のしるしを埋め込み、Mock_Model の結果を引き出す。実際の生成モデルには効かないので、`--skip-mock` で外す。
- 実際の生成モデルを呼ぶと、生成の本文は実行ごとに変わる。本文を固定した値と比べるシナリオは、実環境では一致しないことがある。
- 実行器は、`owner_id` に実行ごとの乱数（`${RANDOM_ID}`）を入れる。実行後、その Owner_ID のデータは、削除のシナリオが消すものを除いて残る。実環境で実行するときは、後始末が必要かを確認する。

## 3. Sample_Client を使う

`verification/sample_client/message_api_client.rb` が Sample_Client の本体で、`example.rb` が使い方の例である。例では、プロジェクトとイベントを作り、情報と説明文を登録して、生成、再生成、生成履歴の一覧の取得を順に行う。

```
MESSAGE_API_BASE_URL=http://127.0.0.1:3000 MESSAGE_API_TOKEN=local-token-main MESSAGE_API_OWNER_ID=user-123 \
  ruby verification/sample_client/example.rb
```

自分のスクリプトからは、次のように呼ぶ。`owner_id` はクライアントの設定で 1 回だけ渡す。

```ruby
require_relative "verification/sample_client/message_api_client"

client = MessageApiClient.new(owner_id: "user-123") # 接続先とトークンは環境変数から読む
project = client.create_project(name: "春の音楽祭", tags: ["音楽祭"], info: { "会場" => "中央公園" })
project_id = project.body["project_id"]
client.create_document(project_id, title: "説明文", body: "地元のバンドが集まる野外ライブです。")
response = client.generate(
  project_id,
  instruction: "開催を親しみやすく告知する", # 呼び出し側が決める指示文
  wait: true # 202（処理中）のとき、Job_ID で結果を待つ
)
puts response.status
puts response.candidates.map { |c| c["body"] }
```

### 呼べる操作

| 操作 | メソッド | エンドポイント |
|---|---|---|
| 稼働確認 | `health` | `GET /health` |
| Platform、Style_Preset の一覧 | `platforms`、`style_presets` | `GET /v1/platforms`、`GET /v1/style-presets` |
| Project の作成・一覧（Tag 検索）・取得・更新・削除 | `create_project`、`list_projects`、`get_project`、`update_project`、`delete_project` | `/v1/projects`、`/v1/projects/{project_id}` |
| Event の作成・一覧・Tag 検索・取得・更新・削除 | `create_event`、`list_events`、`search_events`、`get_event`、`update_event`、`delete_event` | `/v1/projects/{project_id}/events[/{event_id}]`、`GET /v1/events` |
| Info の一覧・取得・登録・削除（Project と Event） | `list_info`、`get_info`、`put_info`、`delete_info`（`event_id:` を渡すと Event の Info） | `.../info[/{key}]` |
| Document の作成・一覧・取得・更新・削除（Project と Event） | `create_document`、`list_documents`、`get_document`、`update_document`、`delete_document`（`event_id:` を渡すと Event の Document） | `.../documents[/{document_id}]` |
| 生成（generate、from_bullets）、校正（proofread） | `generate`、`from_bullets`、`proofread` | `POST /v1/projects/{project_id}/generation-jobs` |
| 再生成 | `regenerate` | `POST /v1/projects/{project_id}/generation-jobs/{job_id}/regenerations` |
| Generation_Job の取得 | `get_job`、`wait_for_job` | `GET /v1/projects/{project_id}/generation-jobs/{job_id}` |
| 生成履歴の一覧 | `list_candidates`、`each_candidate_page` | `GET /v1/projects/{project_id}/candidates` |
| Candidate の取得 | `get_candidate` | `GET /v1/projects/{project_id}/candidates/{candidate_id}` |
| Owner 単位の削除 | `delete_owner` | `DELETE /v1/owners/{owner_id}` |

### Rails_Job の手本になる点

- 認証は `Authorization: Bearer <token>` ヘッダで付ける。
- `owner_id` は `MessageApiClient.new(owner_id: ...)` で 1 回だけ渡し、すべての呼び出しにクエリで付く。
- 生成と再生成では、依頼ごとに `Idempotency-Key` ヘッダを採番する。省略すると UUID を使う。再試行では同じキーを使い回す。
- Project、Event、Document の作成には `Idempotency-Key` を使えないので、応答が得られなかったとき（接続エラー）は再送せず `ConnectionError` を上げる。再送すると、同じものが 2 つできるため。
- Info の key と Tag は、URL エンコードして送る（日本語も使える）。
- Correlation_ID は呼び出し側が渡せる。省略すると `sample-<uuid>` を使う。Rails では ActiveJob の `job_id` を渡すとよい。
- `retryable=true` のエラー（HTTP ステータス 429、503、504）は、`Retry-After` があればその秒数、なければ指数バックオフで待ち、同じ `Idempotency-Key` で再試行する。既定は最初の 1 回を含めて 4 回まで。
- `retryable=false` のエラー（400 系、409、422 など）は再試行しない。
- 応答は `status`、`body`、`error_code`、`retryable?`、`errors`、`items`、`next_cursor`、`candidates` などで読める。エラー応答は `error_code`、`message`、項目ごとの `errors` を表示できる。

採用・不採用は Rails_App 側の管理であり、Message_API には送らない。

## 4. Test_Scenario を実行する

`run_scenarios.rb` が `verification/scenarios/*.yaml` を読み、Message_API に実際に HTTP リクエストを送る。各ステップについて、実際の応答が期待する HTTP ステータス、Result_Envelope の主な項目、エラーコードと一致するかを判定し、一致しない項目を「期待」と「実際」の差分として表示する（要件 20.1）。

ローカルで起動した Mock_Model に対して、すべてのシナリオを実行する例を示す。

```
export MESSAGE_API_BASE_URL=http://127.0.0.1:3000
export TOKEN=local-token-main TOKEN_OTHER=local-token-other
ruby verification/run_scenarios.rb
```

### オプション

| オプション | 内容 |
|---|---|
| `--base-url URL` | 接続先。既定は環境変数 `MESSAGE_API_BASE_URL`。 |
| `--dir DIR` | シナリオのディレクトリ。既定は `verification/scenarios/`。 |
| `--only PATTERN` | シナリオ名またはファイル名に `PATTERN`（部分一致）を含むものだけを実行する。 |
| `--skip-mock` | 名前に `mock` を含むシナリオを外す。実際の生成モデルに向けるときに使う。 |
| `--skip-gateway` | `gateway: true` の印があるステップ（API Gateway の 401 の応答に依存する）を外し、外した件数を表示する。SAM Local に向けるときに使う。 |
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
シナリオ: 232 件
[OK]  health_normal（01_health.yaml、getHealth、normal）
...
結果: 成功 232 件、失敗 0 件（ステップ ... 件のうち、失敗 0 件、未実行 0 件）
```

失敗すると、シナリオ名、ステップ、項目ごとの差分が表示される（例）。

```
[NG]  generate_normal（08_generate.yaml、createGenerationJob、normal）
    ステップ 2: NG
      送信: POST /v1/projects/prj_01.../generation-jobs → HTTP 400 error_code=invalid_request message="..."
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

各操作について、次の区分のシナリオを少なくとも 1 件ずつ含む（要件 20.1）。形式は [scenarios/SCHEMA.md](scenarios/SCHEMA.md) を参照。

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
| `03_projects.yaml` | `createProject`、`listProjects`、`getProject`、`updateProject`、`deleteProject` | `/v1/projects`、`/v1/projects/{project_id}` |
| `04_events.yaml` | `createEvent`、`listEvents`、`getEvent`、`updateEvent`、`deleteEvent` | `/v1/projects/{project_id}/events[/{event_id}]` |
| `05_info.yaml` | `list/get/put/delete` + `ProjectInfo`、`EventInfo` | `.../info[/{key}]`（Project と Event） |
| `06_documents.yaml` | `create/list/get/update/delete` + `ProjectDocument`、`EventDocument` | `.../documents[/{document_id}]`（Project と Event） |
| `07_tags.yaml` | `searchEvents`（と、`listProjects`、`listEvents` の `tag`） | `GET /v1/events`、`GET /v1/projects?tag=`、`GET .../events?tag=` |
| `08_generate.yaml` | `createGenerationJob`（generate） | `POST /v1/projects/{project_id}/generation-jobs` |
| `09_from_bullets_and_proofread.yaml` | `createGenerationJob`（from_bullets、proofread） | 同上 |
| `10_regenerate.yaml` | `createRegeneration` | `POST /v1/projects/{project_id}/generation-jobs/{job_id}/regenerations` |
| `11_history.yaml` | `searchCandidates`、`getCandidate`、`getGenerationJob` | `GET .../candidates[/{candidate_id}]`、`GET .../generation-jobs/{job_id}` |
| `12_delete.yaml` | `deleteOwnerData`（と、Project・Event の削除が配下に及ぼす影響） | `DELETE /v1/owners/{owner_id}` |
| `13_auth.yaml` | すべての `/v1` の操作の `auth_failure`（401 と、別の API_Client からデータに届かないこと）と、Owner と API_Client の分離 | すべて |

Project・Event・Document の作成は `Idempotency-Key` を使わず、再送の判定をしないので、`idempotent_retry` の区分はない（同じ本文を 2 回送ると別のものができることを、`behavior` のシナリオで確かめる）。生成と再生成の再送（`Idempotency-Key`）は `08_generate.yaml`、`09_from_bullets_and_proofread.yaml`、`10_regenerate.yaml` にある。

`GET /health` は認証が要らないので、認証の失敗のシナリオはない。代わりに、不正なトークンを付けても 200 を返すことを確かめるシナリオがある。

### Mock_Model のしるし

Mock_Model は、入力に埋め込んだしるしで結果を切り替える（要件 20.3）。シナリオでは、`instruction` に埋め込む。

| しるし | 再現する結果 |
|---|---|
| なし | 生成の成功。本文の先頭に、背景資料の件数と切り詰めの有無を表す `[ctx p=<Project の Info> e=<Event の Info> pd=<Project の Document> ed=<Event の Document> t=<0 か 1>]` が付く |
| `[mock:too_long]` | 文字数の上限を超える本文 |
| `[mock:duplicate]` | これまでの案と同じ本文 |
| `[mock:policy_violation]` | Content_Policy 違反 |
| `[mock:unavailable]` | 生成モデルの一時的な障害 |
| `[mock:timeout]`、`[mock:timeout:5]` | 生成モデルの応答の遅れ（待つ秒数は既定 30 秒） |

## 継続的インテグレーション

Mock_Model を使う Test_Scenario は、外部のネットワーク接続なしで実行できる。CI では、`verification/local/start_local.sh --no-sam` で起動して、`ruby verification/run_scenarios.rb` を実行し、終了コードで合否を判定する。CI の設定は `.github/workflows/` にある。

## 実 Bedrock のスモークテスト

Mock_Model ではなく、実際の Bedrock（既定は `amazon.nova-lite-v1:0`、東京）を数回呼んで、JSON の解析、イベント名・箇条書きの反映、文字数、校正の変更一覧の整合を確かめる。通常の `pytest` と CI では実行されず、skip の理由が出る。

```sh
MESSAGE_API_SMOKE=1 .venv/bin/pytest tests/smoke -m smoke -s
```

AWS 認証情報（default プロファイルなど）が必要。モデルを変えるときは `MESSAGE_API_SMOKE_MODEL_ID` を指定する。1 回の実行で Bedrock を十数回呼ぶ（少額）。

## デプロイ済み環境に対する実行

CDK でデプロイした環境（本物の API Gateway、Lambda、DynamoDB、Bedrock）に、`run_scenarios.rb` と `examples/` を向ける手順。dev 環境を例にする。

### 1. テスト用の API_Client を用意する

`verification/local/moto_server.py` が入れる 2 件と同じ構成にする。保持期間 365 日、流量上限 10 件/秒、日次上限 1,000 件は、`register` の既定値のままでよい。操作ごとの許可はないので、登録の直後から、すべての操作を呼べる（許可を足す `grant` は廃止した）。

| 環境変数 | client_id（dev の例） | 使い方 |
|---|---|---|
| `TOKEN`（`MESSAGE_API_TOKEN` も同じ値） | `dev-e2e-main` | 通常の呼び出し |
| `TOKEN_OTHER` | `dev-e2e-other` | `dev-e2e-main` のデータに届かないことの確認（認可の失敗） |

まだ登録していない環境では、次のように登録する。

```sh
export PYTHONPATH=src
.venv/bin/python cdk/scripts/manage_clients.py --env dev register --client-id dev-e2e-main
.venv/bin/python cdk/scripts/manage_clients.py --env dev register --client-id dev-e2e-other
```

2.x より前に登録した環境（dev の `dev-e2e-main`、`dev-e2e-other`、Rails アプリ用の登録など）では、登録とトークンをそのまま使える。旧版が保存した操作の許可は読まないので、2.x で増えた Project、Event、Info、Document の操作も、デプロイの直後から呼べる。登録を作り直す必要はないが、作り直して再発行してもよい。旧版で 403 の確認に使った `dev-e2e-noperm`（`TOKEN_NO_PERMISSION`）は不要になり、いまはすべての操作を呼べるので、トークンを失効させる。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env dev revoke-token --client-id dev-e2e-noperm --token <dev-e2e-noperm のトークン>
```

- `manage_clients.py` は boto3 と `message_api` を使うので、プロジェクトの `.venv` で `PYTHONPATH=src` を付けて実行する。
- **API キーも `register` が作る。** REST API の API キーの取得元が `AUTHORIZER` なので、`register` が出す `usage_identifier_key` と同じ値の API キーを Usage Plan `message-api-<env>` に関連付けないと、全操作が 403 になる。`register` は、API キー（名前 `message-api-<env>-<client-id>`）の作成と関連付けまで行う。冪等で、再実行しても増えない。API キーが無い登録済みの API_Client（2026-12-12 の最初の実行で、`register` が API キーを作らなかった時点のもの）には、次を実行する。トークンも API キーの値も表示しない。
```sh
export PYTHONPATH=src
.venv/bin/python cdk/scripts/manage_clients.py --env dev ensure-api-key --client-id dev-e2e-main
```
  `dev-e2e-main`、`dev-e2e-noperm`、`dev-e2e-other` の API キーは、2026-12-12 に手作業で作って関連付けた。以後は `register` が行う。

### 2. トークンの置き場所

トークンは `register` の出力にしか出ず、再表示できない。出力を端末やログに残さず、git 管理外の `verification/.dev-tokens.env`（`.gitignore` 済み、`chmod 600`）に次の 1 行で保存する。値はこの手順書にもコミットにも書かない。

```sh
export MESSAGE_API_TOKEN=... TOKEN=... TOKEN_OTHER=...
```

なくした場合は `manage_clients.py reissue` で発行し直し、古いトークンを `revoke-token` で失効させる。

### 3. 実行する

```sh
source verification/.dev-tokens.env
export MESSAGE_API_BASE_URL=https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/dev   # 末尾の / は付けない
curl -s "$MESSAGE_API_BASE_URL/health"
ruby verification/run_scenarios.rb --skip-mock --skip-nondeterministic
ruby verification/examples/03_generate.rb      # 01〜07 も同じ
```

- `--skip-mock`: 名前に `mock` を含むシナリオ（入力の `[mock:...]` で Mock_Model の結果を引き出すもの）を外す。実モデルには効かないので、必ず付ける。
- `--skip-nondeterministic`: `real_model: skip` の印があるシナリオを外す。校正後の本文と変更一覧を固定値で比べる `proofread_normal`、`proofread_with_no_change_returns_empty_changes`、Mock_Model が本文に付ける背景資料の件数のしるし（`[ctx p=… t=…]`）を比べる `generate_uses_event_and_project_context`、`generate_without_event_has_no_event_context`、`generate_context_truncated_warns`、`generate_works_without_any_context`、Mock_Model の決まった文面（「お知らせ」を含む）でキーワード検索の件数を比べる `history_filters` が対象。外した名前は標準エラーに出る。Mock_Model に向けた実行では付けない（付けなければ印のあるシナリオも実行する）。
- `--skip-gateway` は付けない。本物の API Gateway なので、401 の共通形式もここで確かめられる。
- 流量上限（10 件/秒、バースト 20）: 実行器はリクエストを順に 1 件ずつ送り、1 件あたり 0.1〜数秒かかるため、上限には当たらない。日次上限（1,000 件）に数えるのは生成・校正・再生成だけ。1 回の全シナリオ実行で作る Generation_Job の数を確かめてから、1 日の実行回数を決める。

### 4. 後始末

シナリオは実行ごとに乱数の `owner_id` を使い、Job と Candidate が残る。テストの API_Client（`dev-e2e-*`）の Owner を DynamoDB から列挙し、それぞれ `DELETE /v1/owners/{owner_id}` を、データを作った API_Client のトークンで呼ぶ。物理削除は削除ワーカー（1 時間ごと）が行う。すぐ消したいときは `aws lambda invoke --function-name message-api-<env>-deletion-worker` で起動する。`IDEM` の項目（Idempotency_Key の記録）は Owner 単位ではないため残り、TTL（48 時間）で消える。API_Client の登録と API キーは次回のために残す。

## 動作確認の記録

### 2026-12-31: 構造の作り直し（Project 配下）後のローカル確認（`--no-sam`、Mock_Model）

環境: macOS（arm64）、Ruby 4.0、Python 3.12。`start_local.sh --no-sam` で、API を 3417、moto を 5655 のポートで起動した（`API_PORT`、`MOTO_PORT`）。

| 手順 | コマンド | 結果 |
|---|---|---|
| 実行器の単体テスト | `ruby verification/test/run_scenarios_test.rb` | 19 件成功、失敗 0 件 |
| Sample_Client の単体テスト | `ruby -Itest verification/sample_client/test/message_api_client_test.rb` | 26 件成功、失敗 0 件 |
| シナリオの静的検査 | `pytest tests/unit/test_scenarios_static.py` | 全件成功 |
| 全シナリオ | `ruby verification/run_scenarios.rb` | 成功 232 件、失敗 0 件（ステップ 977 件、未実行 0 件）、終了コード 0 |
| examples | `ruby verification/examples/0N_*.rb`（N は 1〜7） | 7 件とも終了コード 0 |

3 回目の最終レビューの修正（Info の key の文字、曜日の表記、認可の作り直し）の後に、同じ手順（`TOKEN` と `TOKEN_OTHER` の 2 つだけ）で実行した結果は、全シナリオが成功 231 件、失敗 0 件（ステップ 1,072 件、未実行 0 件）、終了コード 0、実行器の単体テストが 19 件、Sample_Client の単体テストが 26 件、どちらも失敗 0 件だった。権限のないトークンで 403 を確かめていた 1 件（`auth_no_permission_cannot_create_anything`）を除いたので、シナリオは 1 件減った。

SAM Local（`--no-sam` なし）と、デプロイ済みの dev 環境は、この記録の時点では実行していない（Docker と dev への操作が必要なため）。dev に向ける前に、`cdk/scripts/purge_legacy_items.py --env dev --dry-run` で旧項目を確かめる（`OPERATION.md` のデプロイ順序）。
