# Test_Scenario の形式

`verification/scenarios/*.yaml` に置く Test_Scenario の形式を定める。実行器（`run_scenarios.rb`）はこの形式を読む。静的な確認は `tests/unit/test_scenarios_static.py` が行う。

## ファイルとシナリオ

- 1 つのファイルに、YAML のドキュメント区切り `---` で複数のシナリオを書ける。
- ファイルはファイル名の昇順に、ファイル内は上から順に実行する。シナリオどうしは独立で、実行の順序に依存しない。
- シナリオの中のステップは上から順に実行する。ステップが失敗しても、後続のステップは実行する（取り込んだ値が足りない後続のステップは「未実行」として数える）。

## シナリオ

| キー | 必須 | 内容 |
|---|---|---|
| `name` | はい | シナリオの名前。全ファイルで一意。 |
| `description` | はい | 何を確かめるかの 1 文。 |
| `operation` | はい | 主に確かめる操作の `operationId`（OpenAPI の定義と同じ）。 |
| `category` | はい | 区分。`normal`（正常）、`invalid_input`（入力の検証の失敗）、`idempotent_retry`（冪等な再送。GET では同じ操作の繰り返し）、`auth_failure`（認証と認可の失敗。401 と、別の API_Client からデータに届かないこと）、`behavior`（上の 4 つに入らない、操作に固有の挙動。Mock_Model のしるし、別の API_Client のデータの隔離など）。 |
| `requirements` | はい | 関連する要件の受け入れ基準の番号（例: `"15.3"`）の配列。 |
| `steps` | はい | ステップの配列（1 件以上）。 |
| `real_model` | いいえ | `skip` なら、実際の生成モデル（Bedrock）では成立しないシナリオ。固定の文面や変更一覧など、Mock_Model の決まった出力に依存する期待を持つ。`run_scenarios.rb --skip-nondeterministic` で実行から外す。Mock_Model に向けた実行では、印があっても実行する。既定は印なし。 |

## ステップ

| キー | 必須 | 内容 |
|---|---|---|
| `request` | はい | 送るリクエスト。 |
| `expect` | はい | 期待する応答。 |
| `capture` | いいえ | 応答から値を取り込み、後続のステップで `{名前}` として使う。 |
| `reuse_idempotency_key` | いいえ | 名前。この名前で前のステップが採番した Idempotency-Key を、このステップの `Idempotency-Key` ヘッダに入れる（再送）。前のステップのヘッダには `Idempotency-Key: "${IDEMPOTENCY_KEY:名前}"` と書く。 |
| `gateway` | いいえ | `true` なら、API Gateway が返す 401 の応答（認証失敗の本文と、authorizer の例外の 401 への変換）に依存するステップ。`run_scenarios.rb --skip-gateway` で実行から外す（SAM Local は本物と違う応答を返すため）。`auth_failure` の区分で 401 を期待するステップに付ける。既定は `false`。 |

### request

| キー | 必須 | 内容 |
|---|---|---|
| `method` | はい | `GET`、`POST`、`PUT`、`PATCH`、`DELETE` のいずれか。 |
| `path` | はい | `/` で始まるパス。クエリ文字列を含められる（`/v1` の操作の `owner_id` もここに `?owner_id=owner-${RANDOM_ID}` と書く）。`{名前}` を前のステップの `capture` の値で置き換える（パスとクエリに入れる値は実行器が URL エンコードする）。 |
| `headers` | いいえ | ヘッダ。`Idempotency-Key` も書ける（`${IDEMPOTENCY_KEY:名前}`）。`Authorization` は `Bearer ${TOKEN}` のように書く。トークンなしは `Authorization` を書かない。不正なトークンは `Bearer invalid-token-${RANDOM_ID}` のように書く。`Content-Type: application/json` は本文があるとき実行器が付ける。 |
| `body` | いいえ | JSON の本文（YAML の連想配列で書く）。 |

### 実行器が置き換える文字列

文字列の中のどこにでも書ける（`owner-${RANDOM_ID}` のように、文字列の一部でもよい）。パス、ヘッダ、本文、期待値のすべてで置き換える。

| 書き方 | 置き換える値 |
|---|---|
| `${TOKEN}` | 環境変数 `TOKEN`。正常に使える API_Client のトークン。 |
| `${TOKEN_OTHER}` | 環境変数 `TOKEN_OTHER`。`TOKEN` とは別の API_Client のトークン。操作ごとの許可はないので、どの操作も呼べる。 |
| `${RANDOM_ID}` | 実行ごと、シナリオごとに 1 回採番するランダムな文字列（英小文字と数字だけ、16 文字程度）。同じシナリオの中では同じ値。Owner_ID、Correlation_ID を実行ごとに分けるために使う。 |
| `${IDEMPOTENCY_KEY:名前}` | シナリオごとに、名前ごとに 1 回採番する Idempotency-Key（実行ごとに一意）。同じシナリオの中で同じ名前は同じ値。 |

`{名前}`（`$` なし）は `capture` で取り込んだ値の参照。

- 期待値が `"{名前}"` のように文字列全体で 1 つの参照のときは、取り込んだ値を元の型のまま使う（件数は整数）。
- 文字列の一部にある参照は、文字列に直して埋め込む。
- 参照できるのは、前のステップで取り込んだ値だけ。同じステップの `capture` は参照できない。

### expect

| キー | 必須 | 内容 |
|---|---|---|
| `status` | はい | 期待する HTTP ステータス（整数）。 |
| `json` | いいえ | 応答本文の JSON への期待。`パス: 条件` の連想配列。すべての条件を満たすこと。 |
| `headers` | いいえ | 応答ヘッダへの期待。`ヘッダ名: 条件`。ヘッダ名は大文字と小文字を区別しない（例: `Retry-After: {exists: true}`）。 |

#### パス

JSONPath の小さな部分集合。`$` から始め、`.名前`（連想配列の項目）、`[0]`（配列の添字。負の値は末尾から）、`[*]`（配列のすべての要素を集めた配列）を続ける。例: `$.candidates[0].body`、`$.errors[*].field`。

- 項目がなければ「存在しない」として扱う。`exists: false` 以外の条件は失敗する。
- JSON の `null` は存在する値として扱う（`$.error: null` は項目が `null` であることを確かめる）。
- 項目が `null` であることは `$.job_id: null`（`eq: null` の省略形）で確かめる。エラー応答の `job_id` は OpenAPI（ErrorResponse で required かつ nullable）どおり、項目は存在して値が `null` になる。`{exists: false}` では確かめられない。

#### 条件

- スカラー（文字列、数値、真偽、`null`）は「等しい」（`eq`）の省略形。
- 連想配列は演算子の組。すべてを満たすこと。

| 演算子 | 意味 |
|---|---|
| `eq` | 等しい。 |
| `ne` | 等しくない。 |
| `exists` | `true` なら存在する、`false` なら存在しない。 |
| `type` | 型。`string`、`integer`、`number`、`boolean`、`array`、`object`、`null` のいずれか。 |
| `contains` | 文字列なら部分文字列を含む。配列ならその値と等しい要素がある。 |
| `not_contains` | `contains` の否定。 |
| `contains_all` | 値の配列のすべてを含む（配列に対する `contains` を全部）。 |
| `count` | 配列の件数と等しい。 |
| `count_gte`、`count_lte` | 配列の件数が以上、以下。 |
| `gt`、`gte`、`lt`、`lte` | 数値の比較。 |

### capture

`名前: パス` の連想配列。値は応答本文の JSON から取り込む。

- `名前: $.job_id` は、その値をそのまま取り込む。
- `名前: {count_of: $.items}` は、配列の件数を取り込む。

取り込んだ名前は、同じシナリオの後続のステップだけで使える。

## 例

```yaml
name: generate_replay_same_key_same_body
description: 同じ Idempotency-Key と同じ本文の再送は、同じ Job_ID の結果を 200 で返す。
operation: createGenerationJob
category: idempotent_retry
requirements: ["15.2"]
steps:
  - request:
      method: POST
      path: /v1/projects/prj_1/generation-jobs?owner_id=owner-${RANDOM_ID}
      headers:
        Authorization: "Bearer ${TOKEN}"
        Idempotency-Key: "${IDEMPOTENCY_KEY:gen}"
      body:
        instruction: 音楽祭の開催を告知する
    expect:
      status: 200
    capture:
      job_id: $.job_id
  - reuse_idempotency_key: gen
    request:
      method: POST
      path: /v1/projects/prj_1/generation-jobs?owner_id=owner-${RANDOM_ID}
      headers:
        Authorization: "Bearer ${TOKEN}"
      body:
        instruction: 音楽祭の開催を告知する
    expect:
      status: 200
      json:
        $.job_id: "{job_id}"
```

（実際のシナリオは、先のステップで Project を作り、`project_id` を取り込んで `/v1/projects/{project_id}/...` のように使う。）

## 区分の網羅（要件 20.1）

各操作に当てはまる区分は次のとおり。`tests/unit/test_scenarios_static.py` が、すべての操作に当てはまる区分のシナリオがあることを確かめる。

| 操作（operationId） | normal | invalid_input | idempotent_retry | auth_failure |
|---|---|---|---|---|
| getHealth | ○ | 入力がない | ○（繰り返し） | 認証が不要（認証なしで 200） |
| listPlatforms、listStylePresets | ○ | 入力がない | ○（繰り返し） | ○ |
| createProject、createEvent、create*Document | ○ | ○ | 再送の判定をしない（`behavior` で、別のものができることを確かめる） | ○ |
| listProjects、listEvents、searchEvents、list*Info、list*Documents、searchCandidates | ○ | ○（limit、cursor、Tag、存在しない親） | ○（繰り返し） | ○ |
| get*、update*、delete*（Project、Event、Info、Document、Job、Candidate） | ○ | ○（存在しない ID は 404、入力の誤りは 400） | ○（繰り返し。update は同じ更新、delete は 204 のあとに 404） | ○ |
| put*Info | ○ | ○ | ○（201 のあとに 200） | ○ |
| createGenerationJob、createRegeneration | ○ | ○ | ○（`Idempotency-Key` の再送） | ○ |
| deleteOwnerData | ○ | ○ | ○ | ○ |

認証と認可の失敗（`auth_failure`）は、すべての `/v1` の操作について `13_auth.yaml` にある（`listPlatforms` と `listStylePresets` は `02_catalog.yaml`）。操作ごとの許可はないので、403 は確かめない。各シナリオは、トークンなしと不正なトークンの 401 に加えて、`TOKEN` の API_Client が作ったデータに、別の API_Client（`TOKEN_OTHER`）から同じ `owner_id` で届かないこと（404、または一覧に現れないこと）を確かめる。`listPlatforms` と `listStylePresets` は API_Client ごとのデータを持たないので、401 だけを確かめる。

## Mock_Model のしるし

Mock_Model を使う実行でだけ成り立つシナリオは、`[mock:too_long]`（文字数超過）、`[mock:duplicate]`（これまでの案と同じ本文）、`[mock:unavailable]`（一時的な障害）を、`instruction`（再生成では追加の指示）に埋め込む。実際の生成モデルに向けるときは、これらのしるしを使うシナリオ（名前に `mock` を含む）を実行から外す。
