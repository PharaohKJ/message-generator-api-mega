# verification: Rails_App なしで Message_API を試す手順書

Verification_Toolkit の使い方を説明する（要件 26.11）。Rails_App を用意しなくても、Ruby のスクリプトだけで Message_API を呼び出して確かめられる。

Verification_Toolkit は次の 3 つでできている。

| 部品 | 場所 | 役割 |
|---|---|---|
| Mock_Model で起動する手段 | `verification/local/` | 外部の生成モデル（Bedrock）と Content_Policy（Guardrails）を呼ばず、あらかじめ決めた結果で Message_API をローカルに起動する。 |
| Sample_Client | `verification/sample_client/` | Message_API の各操作を呼ぶ Ruby のクラス。Rails_Job の呼び出し方の手本として読める。 |
| Test_Scenario と実行器 | `verification/scenarios/`、`verification/run_scenarios.rb` | 各操作の期待する応答を YAML で定め、実際の応答と突き合わせる。 |

Sample_Client と実行器は、Ruby の標準ライブラリだけを使う。gem のインストールは要らない。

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

Ctrl+C で moto サーバと API が止まる。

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
