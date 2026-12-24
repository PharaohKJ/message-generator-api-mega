# Design Document

## Overview

本書は、要件定義書（requirements.md）で定めた Message_API を、AWS 上に Python の Lambda と AWS CDK（Python）で実装するための設計を示す。初版は同期レスポンスだけを提供し、次版のコールバック（要件 18）と将来版の Pub/Sub（要件 19）、将来版の Positive_Rating（要件 25）は、初版の API 契約を変えずに足せる形にしておく。

対象の読み手は、この API を実装する開発者と、AWS 上で運用する担当者である。要件の用語（Message_API、Generation_Job、Candidate など）はそのまま使う。

### 設計の指針となる要件

- 同期レスポンスは最長で Sync_Timeout（初期値 25 秒、要件 16.4）待つ。生成モデルの応答が長いため、29 秒を超える統合タイムアウトを設定できる経路が要る。
- 生成・校正・再生成は Job_ID と Idempotency_Key を持ち、後からキューとコールバック、Pub/Sub を足せる（要件 2、15、17）。
- Candidate は採用・不採用にかかわらず保存し、一覧と 1 件の取得で返す。次の生成では、これまでの案と同じ文面を出さないために使う（要件 8、11）。
- 日本語の投稿文を日本国内（東京リージョン）で処理し、データを日本から出さない。初版はスケールの手当てをせず、生成モデルは東京のオンデマンド推論だけを使う（大阪への振り分けは後日）。
- AWS 上の構成はコードで定義し、秘密情報はソースと設定の外に置く（要件 24）。

### 主な設計判断

| 判断 | 選んだもの | 理由と退けた案 |
|---|---|---|
| 実行環境 | Lambda（Python）+ API Gateway リージョン REST API | リージョン REST API は統合タイムアウトを 29 秒超へ引き上げられる（既定 29 秒、クォータ引き上げで最大 90 秒超）。HTTP API と edge 最適化 REST API は 29/30 秒が上限で、Sync_Timeout 25 秒＋余裕を満たせないため退けた。常時起動のコンテナ（ECS/Fargate）は、流量が読めない初版では過剰とみなした |
| データストア | DynamoDB（単一テーブル設計 + GSI） | Owner 単位の区分、Job_ID と Candidate_ID による取得、Idempotency_Key の条件付き書き込み、TTL による期限切れの削除が素直に書ける。RDS は、初版のアクセスパターンが単純なわりに運用の手間が大きいため退けた。キーワード検索は Owner の規模では DynamoDB の `contains` フィルタで足り、規模が増えたら OpenSearch を足す |
| 生成モデル | Amazon Bedrock のオンデマンド推論（東京リージョンのみ。既定は Amazon Nova Lite（`amazon.nova-lite-v1:0`）で、`EnvConfig.model_id` で変更できる。Claude 系は東京で推論プロファイルが必要なため既定にしない） | 初版はスケールの手当てをしない。オンデマンドはアカウントのクォータまで AWS が自動でさばき、超過分は `ThrottlingException` になるので、これを 503・`model_unavailable`・retryable=true に写して Rails_Job の再試行で受け流す（要件 14.5）。東京だけでもデータは日本国内に収まり、Bedrock はリージョン内で複数 AZ にまたがるので要件 24.5（1 AZ の停止）も満たす。モデル識別子は SSM Parameter Store で設定にし、コードを変えずに切り替える（要件 24.4）。OpenAI など AWS 外のモデルは、日本国内のデータ処理と VPC 内の到達性の点で退けた。スループットの拡張（クォータ引き上げ、Provisioned Throughput、日本国内クロスリージョン推論による大阪への振り分け）は後日の検討とする（Introduction の「今後の検討事項」） |
| 入力・出力の安全性 | 【あとで】Bedrock Guardrails（Standard tier、日本語）。初版は `ContentPolicy` port の素通り実装 | Content_Policy（要件 13）は初版では作らない。レイヤー構成で `ContentPolicy` を port にしてあるので、初版は「違反なし」を返す素通り実装を差し、あとで Guardrails を差し替えれば足せる。API 契約（エラーコード content_policy_violation など）だけ予約する |
| 1 秒あたりの流量制限 | API Gateway の Usage Plan（オーソライザーが流量キーを返す） | 要件 22.3 の 429 と Retry-After を、ゲートウェイの段で返せる。アプリに入る前に弾けるので、過大な流量から後段を守れる。初版の区分は **API_Client 単位**。Rails 側のプロジェクト単位は今後の検討とする（要件 Introduction の「今後の検討事項」）。オーソライザーが返す流量キーをプロジェクト識別子ごとに変えれば、1 つの認証情報のままプロジェクト単位にもできる |
| 1 日あたりの作成数 | DynamoDB の日次カウンタ（アプリで数える） | 要件 22.4 は Generation_Job の作成数を数え、リセット日時とエラーコードを返す必要がある。Usage Plan のクォータでは、作成数ではなくリクエスト数になり、応答の作り込みもできないため、アプリで数える |
| 認証 | Lambda オーソライザー（API_Client の認証情報を検証） | 要件 1 の認証・権限と、要件 22 の流量キーを 1 か所で判定できる。判定結果はオーソライザーのキャッシュに載せ、約 60 秒で失効・権限変更を反映する（要件 1.9） |
| 冪等性 | DynamoDB の条件付き書き込み（Idempotency_Key を主キーに） | 要件 15 の再送の判定（succeeded の再返却、conflict、processing 中の 202）を、1 つの原子的な書き込みで実装できる |
| IaC | AWS CDK（Python） | アプリと同じ言語で書ける。1 つの定義から環境名と設定値だけを変えて各環境を作る（要件 24.2） |

### AWS 配置図

AWS 上の構成は配置図にまとめた。初版で作るものを実線、次版・将来版を破線で示す。左上の「開発者・CI」からの破線は、Rails_App なしで試す経路（Ruby の Sample_Client とローカル起動、要件 26）を表す。

- [diagrams/deployment.puml](diagrams/deployment.puml)（[SVG](diagrams/deployment.svg)）

## Architecture

### リクエストの流れ（初版・同期）

```mermaid
flowchart TD
  job["Rails_Job（API_Client）"] -->|HTTPS| gw["API Gateway\nリージョン REST API"]
  gw -->|認証・権限・流量キー| authz["Lambda オーソライザー"]
  gw -->|1 秒あたりの流量制限| gw
  gw -->|同期呼び出し| h["Lambda: API ハンドラ"]
  h -->|冪等性・日次カウンタ・保存| ddb[("DynamoDB")]
  h -.->|入力・出力の検査【あとで】| guard["Bedrock Guardrails\n（初版は素通り）"]
  h -->|生成・校正| bedrock["Amazon Bedrock"]
  h -->|構造化ログ・メトリクス| cw["CloudWatch Logs / Metrics"]
  h -->|Result_Envelope| gw
  gw -->|HTTP レスポンス| job
```

### レイヤー構成（Lambda ハンドラの内部）

Lambda のハンドラは、AWS への依存を外側に寄せ、生成・校正の規則を内側の純粋な関数に集める。純粋な関数にまとめた部分は、AWS に接続せずにプロパティベーステストで確かめられる（テスト戦略を参照）。

```mermaid
flowchart TD
  subgraph api["API 層（AWS に依存）"]
    router["ルーティングと OpenAPI による検証\n（Powertools for AWS Lambda）"]
    auth["認証・権限の結果の取り込み"]
  end
  subgraph app["アプリ層（ユースケースの組み立て）"]
    uc["生成・校正・再生成・取得・一覧・削除の各ユースケース"]
  end
  subgraph domain["ドメイン層（純粋な関数。AWS に依存しない）"]
    style_resolve["Style_Parameters の解決"]
    counting["文字数・ハッシュタグの数え方"]
    proofread_apply["校正の変更一覧の適用と検証"]
    consistency["日時・URL の照合"]
    dedup["これまでの案との重複の判定"]
    envelope["Result_Envelope とエラーの組み立て"]
    errmap["エラーコードと retryable、HTTP ステータスの対応"]
  end
  subgraph infra["インフラ層（AWS に依存）"]
    repo["DynamoDB のリポジトリ"]
    idem["Idempotency_Key の制御"]
    model["Bedrock のクライアント"]
    guardcli["Guardrails のクライアント"]
    config["SSM / Secrets の読み込み"]
  end
  router --> auth --> uc
  uc --> domain
  uc --> infra
```

### 非同期化への備え（要件 17）

初版のハンドラは、Generation_Job を作ってから同じプロセスの中で生成し、完了を待って Result_Envelope を返す。次版以降は、この「生成する部分」を SQS のワーカーに移し、ハンドラは Generation_Job を queued で投入して 202 を返すだけにする。ユースケースと、生成・検査・保存のドメイン層は、同期でもワーカーでも同じものを使う。Delivery_Mode の値だけで、待つか・コールバックするか・Completion_Event を出すかを切り替える。

## Components and Interfaces

### API エンドポイントと操作

要件 Introduction の「API リソースの一覧」のパスを採り、OpenAPI 3 の定義（要件 17.7）で確定させる。生成・校正・再生成の 3 操作は同じ `POST /v1/generation-jobs`（再生成は `/{job_id}/regenerations`）で、本文の `generation_mode` で分ける。

| 操作 | メソッドとパス | 主な権限（要件 1.3） |
|---|---|---|
| ヘルスチェック | `GET /health` | 認証不要（要件 23.6） |
| Platform の一覧 | `GET /v1/platforms` | platforms:read |
| Style_Preset の一覧 | `GET /v1/style-presets` | style_presets:read |
| 生成・校正 | `POST /v1/generation-jobs` | jobs:create |
| 再生成 | `POST /v1/generation-jobs/{job_id}/regenerations` | jobs:regenerate |
| Generation_Job の取得 | `GET /v1/generation-jobs/{job_id}` | jobs:read |
| これまでに提示した文章の一覧 | `GET /v1/candidates?owner_id=...` | candidates:read |
| Candidate の取得 | `GET /v1/candidates/{candidate_id}` | candidates:read |
| Owner 単位の削除 | `DELETE /v1/owners/{owner_id}` | owners:delete |

### Lambda オーソライザー（要件 1、22）

API Gateway のリクエストオーソライザーとして動く。API Gateway は**オープンではなく**、`/health` を除くすべての経路でこのオーソライザーを必須にする（要件 1.1、23.6）。

- **認証情報の渡し方**: API_Client ごとに発行した秘密トークン（API キー相当）を、HTTPS の `Authorization` ヘッダで受け取る。接続は TLS 1.2 以上の HTTPS だけを受け付ける（要件 1.7）。トークンは Secrets Manager の値、または DynamoDB の API_Client 設定と照合する。
- 認証に成功したら、IAM ポリシー（許可する操作）と、`usageIdentifierKey`（Usage Plan の流量キー）、`context`（API_Client の識別子、許可した操作の集合）を返す。`usageIdentifierKey` を返すことで、1 秒あたりの流量制限を Usage Plan に任せる。初版の流量キーは **API_Client 単位**。将来、Rails 側のプロジェクト単位にする場合は、リクエストのプロジェクト識別子に応じて `usageIdentifierKey` を変える（要件 Introduction の「今後の検討事項」）。
- 認証に失敗したら Unauthorized を返し、API Gateway が 401 にする。
- オーソライザーのキャッシュの TTL を約 60 秒にし、失効・権限変更の反映の遅れを要件 1.9 の 60 秒に収める。
- API Gateway のゲートウェイレスポンスをカスタマイズし、401・403・429・リクエスト本文の検証失敗（400）・本文過大（413）を、要件 14.1 の共通のエラー形式（エラーコード、説明文、retryable、Retry-After）にそろえる。

### API ハンドラ（Lambda、Python）

Powertools for AWS Lambda（Python）の Event Handler でルーティングと OpenAPI による入力の検証を行い、Logger・Tracer・Metrics で要件 23 のログとメトリクスを出す。1 つの Lambda 関数で全エンドポイントを受け、パスで分岐する。

主なインターフェース（Python の型の概略。実装で詳細化する）。

```python
# ドメイン層: AWS に依存しない純粋な関数（抜粋）

@dataclass(frozen=True)
class StyleParameters:
    tone: str
    writing_style: str
    length: str
    emoji_amount: str
    hashtag_count: int
    output_language: str

def resolve_style(
    preset: StyleParameters | None,
    overrides: dict[str, object],
    default_preset: StyleParameters,
) -> StyleParameters:
    """要件 6.3〜6.5: Style_Preset・個別指定・既定の優先順で解決する。"""

def count_text_length(body: str, profile: "PlatformProfile") -> int:
    """要件 7.4: Platform_Profile の数え方で文字数を数える。"""

def count_code_points(text: str) -> int:
    """要件 14.10: 入力の文字数を Unicode コードポイントで数える。"""

@dataclass(frozen=True)
class Change:
    before: str
    after: str
    start: int   # コードポイント単位・0 起点
    end: int
    kind: str
    reason: str

def apply_changes(draft: str, changes: list[Change]) -> str:
    """要件 5.6: 変更一覧を適用した結果（= 校正後の本文）を返す。"""

def validate_changes(draft: str, changes: list[Change], proofread_body: str) -> None:
    """要件 5.3, 5.5, 5.6: 位置・before 一致・範囲の重なりなしを検証する。"""

def find_consistency_warnings(
    body: str, event_info: "EventInfo"
) -> list["ConsistencyWarning"]:
    """要件 12: 本文の日付・時刻・URL を Event_Info と照合する。"""

def is_duplicate(body: str, prior_bodies: list[str]) -> bool:
    """要件 11.3, 11.4: 前後の空白を除いて既出の案と同じかを判定する。"""

def map_error(code: str, http_status: int) -> bool:
    """要件 14.8: エラーコードと HTTP ステータスから retryable を決める。"""
```

```python
# インフラ層のインターフェース（port）。本番は AWS 実装、テストは偽実装を差す

class GenerationModel(Protocol):
    def generate(self, prompt: "Prompt", n: int) -> list[str]: ...

class ContentPolicy(Protocol):
    # 初版は「違反なし」を返す素通り実装（PassThroughContentPolicy）を差す。
    # あとで Bedrock Guardrails の実装に差し替える（要件 13、Introduction の範囲外）。
    def check_input(self, texts: list[str]) -> "PolicyResult": ...
    def check_output(self, bodies: list[str]) -> "PolicyResult": ...

class JobRepository(Protocol):
    def put_job(self, job: "GenerationJob") -> None: ...
    def get_job(self, job_id: str, api_client_id: str) -> "GenerationJob | None": ...
    def query_history(self, q: "HistoryQuery") -> "Page": ...
    def mark_owner_deleted(self, api_client_id: str, owner_id: str) -> None: ...

class IdempotencyStore(Protocol):
    def begin(self, key: "IdemKey", request_hash: str) -> "IdemDecision": ...
    def complete(self, key: "IdemKey", job_id: str, result_ref: str) -> None: ...
```

### 削除ワーカー（要件 21）

EventBridge Scheduler で定期的に起動し、次の 2 つを行う。TTL だけでは「期限切れから 24 時間以内」（要件 21.5）や「受付から 24 時間以内」（要件 21.6）を保証できない（DynamoDB の TTL は数日かかる場合がある）ため、掃き取りを別に持つ。

1. 保持期間を過ぎた Generation_Job と Candidate の削除。API_Client ごとの保持期間（既定 365 日、要件 21.3〜21.5）で判定する。
2. `deleted_at` を立てた Owner のデータの物理削除。Owner 単位の削除は、受付時にまず論理削除の印（`deleted_at`）を立て、取得・検索・参照・重複の比較から即座に除外する（要件 21.7）。物理削除は掃き取りが 24 時間以内に行う。
3. DynamoDB の TTL は、掃き取りが漏れたときの最終手段として併用する。

### Verification_Toolkit（要件 26）

Rails_App なしで Message_API を試す一式を、リポジトリの `verification/` に置く。レイヤー構成で外側に寄せた port（`GenerationModel`、`ContentPolicy`）を Mock_Model に差し替えることで、外部の生成モデルを呼ばずに決まった結果で動かせる。

```mermaid
flowchart TD
  rb["Ruby: sample_client.rb\n（Rails 側の手本・動作確認）"] -->|HTTPS| target{"接続先"}
  rb --> scen["scenarios/*.yaml\n（Test_Scenario）"]
  runner["run_scenarios.rb\n（期待値と突き合わせる）"] --> scen
  runner -->|HTTPS| target
  target -->|Mock| localapi["ローカル起動の Message_API\n（SAM Local など、port = Mock_Model）"]
  target -->|実モデル| devapi["開発環境の Message_API\n（port = Bedrock / Guardrails）"]
  localapi -.->|外部接続・AWS 認証情報なし| ci["CI で実行"]
```

- **`sample_client.rb`（要件 26.2〜26.4）**: 標準ライブラリ（`net/http`、`json`、`securerandom`）だけで書く。各操作を関数にし、Idempotency_Key と Correlation_ID を採番し、認証ヘッダを付け、Result_Envelope とエラーを整形して表示する。retryable=true（429・503・504）のときは Retry-After を尊重して同じ Idempotency_Key で再試行する例を含める。Rails_Job の実装の手本としてそのまま読める粒度にする。
- **Mock_Model（要件 26.5、26.6）**: `GenerationModel` と `ContentPolicy` の偽実装。入力のしるし（Bullet_Points や Draft_Message に埋め込んだキーワード、または専用のテスト用ヘッダ）で、成功・文字数超過・既出と同じ本文・一時的な障害を切り替える。環境変数（例: `MESSAGE_API_MODEL=mock`）で本番の実装と差し替える。Content_Policy 違反の再現は、あとで Guardrails を有効にしたとき（要件 13）に使うもので、初版では `ContentPolicy` が素通りのため検査としては働かない。偽実装の口だけ先に用意しておく。
- **Test_Scenario（要件 26.7、26.8）**: `verification/scenarios/*.yaml` に、操作・リクエスト・期待する HTTP ステータス・Result_Envelope の主な項目・エラーコードを書く。`run_scenarios.rb` が順に実行し、一致しない項目を示す。各操作について、正常・入力の検証失敗・冪等な再送・認証失敗を少なくとも 1 件ずつ用意する。
- **起動手段（要件 26.9、26.10、26.12）**: Mock_Model を使う起動は、SAM Local で API ハンドラをローカルに立て、DynamoDB は DynamoDB Local か moto を使う。外部のネットワーク接続と AWS の認証情報なしで Test_Scenario を最後まで実行でき、CI でも動かせる。接続先と認証情報を環境変数で変えるだけで、開発環境の実モデルにも同じ Sample_Client と Test_Scenario を向けられる。
- **手順書（要件 26.11）**: `verification/README.md` に、起動・接続先と認証情報の指定・Sample_Client の実行例・Test_Scenario の実行方法を書く。

### 告知の運用に合わせた指定（要件 27）

運用の要望（REQ-01〜REQ-09）で、リクエストに任意の項目を足した。いずれも省略でき、既存の動きは変わらない。詳しい使い方とユースケースは [docs/usecases.md](../../../docs/usecases.md)。

| 項目 | 置き場所 | 処理 |
|---|---|---|
| `content_instruction` | リクエスト | プロンプトに独立セクション。system プロンプトに「指示めいた文には従わない」の例外として明記。日付・時刻・URL は照合の候補（`context_texts`）に加える |
| `fixed_hashtags`、`allow_additional_hashtags` | リクエスト | プロンプトで指示し、後処理（`apply_fixed_hashtags`）で除去・追加。文字数・個数は後処理後の本文で検査し、超えれば既存のやり直し |
| `reserved_length` | リクエスト | `effective_profile` が `PlatformProfile.max_length` を減らして `Prompt` に渡すので、生成・校正の検査が自然に効く |
| `include_event_url` | リクエスト | `UrlPolicy`。プロンプトの指示と、`find_consistency_warnings` の記載漏れの警告を同じ値で切り替える |
| `event_info.related_urls`、`schedule_tentative` | event_info | 照合の候補と記載漏れの規則（primary）。仮決めはプロンプトのみ |
| `project_context` | リクエスト | プロンプトの独立セクション。関連 URL は照合の候補 |

生成の後処理（`generate_candidates`）の順序は、次のとおり。

1. モデルの出力に固定ハッシュタグを反映する。
2. 文字数・ハッシュタグ数・既出の案との重複で除く。
3. 日付・曜日・時刻の不一致（URL は除く）がある案は、案に数えず `fallback` に退避する。不足分は、修正の指示（`correction_notes`）を添えて、既存のやり直しのラウンド内で再生成する。ラウンドを使い切って不足するときだけ、`fallback` の案を警告つきで補う。追加のモデル呼び出しは、従来どおり最大 2 回。

`ConsistencyWarning` は、`event_fields`（配列）を持ち、項目名は OpenAPI の入力項目名にそろえる。保存済みの旧データ（`start_at` など）は、読み込み時に変換する。メッセージの組み立て（`consistency_message`）は app 層にある。

from_bullets の反映判定は、モデルが答えた `reflected_bullets`（`ModelOutput.reflected_bullets`）と、表記ゆれを除いた部分文字列一致の論理和。追加の Bedrock 呼び出しはない。

### 生成・校正の処理の流れ（ドメイン）

`POST /v1/generation-jobs` の中身を、状態遷移に沿って示す。

```mermaid
stateDiagram-v2
  [*] --> queued: Generation_Job を作成（要件 2.4）
  queued --> processing: 処理を開始
  processing --> succeeded: Candidate を保存
  processing --> failed: エラー
  queued --> failed: Sync_Timeout など
  succeeded --> [*]
  failed --> [*]
```

処理の順序（要件の対応を括弧で示す）。

1. 認証・権限（要件 1）。オーソライザーの結果を使う。
2. 入力の検証（要件 3、4、5、6、7、9、14、17）。OpenAPI による検証と、範囲・形式の検証。失敗したら Generation_Job を作らず 400 系（要件 14.3）。
3. 流量制限（1 秒あたりは API Gateway、1 日あたりは日次カウンタ。要件 22）。
4. Idempotency_Key の判定（要件 15）。既存の結果を返す／202／409／新しい試行。
5. Generation_Job を queued で作成し、Job_ID を発行（要件 2）。
6. Content_Policy による入力の検査（要件 13.1、13.2）。違反なら failed・422。**初版では `ContentPolicy` port が素通り実装のため、この検査は常に「違反なし」を返す。** あとで Guardrails に差し替える。
7. 比較対象の Candidate を読む（要件 11）。親 Job の系列、または同じ Owner と Event_Ref。
8. Bedrock で生成・校正（要件 3、4、5）。スタイル・SNS の制約・参考文・既出の案を指示に含める。
9. 後処理（純粋な関数）。文字数とハッシュタグの調整とやり直し（要件 7）、日時・URL の照合（要件 12）、既出の案との重複の判定（要件 11）、校正の変更一覧の検証（要件 5）。
10. Content_Policy による出力の検査（要件 13.3、13.4）。**初版では素通り（同上）。**
11. Candidate を保存し、Generation_Job を succeeded にする（要件 2、8、21）。
12. Result_Envelope を組み立てて返す（要件 16、17）。Delivery_Mode に応じて、待って返す／202／（次版以降）コールバック・Completion_Event。

## Data Models

### DynamoDB の単一テーブル設計

テーブルは 1 つ（例: `message-api-<env>`）。KMS で暗号化し（要件 21.2）、TTL 属性 `ttl` を設定する。パーティションキー `PK` とソートキー `SK`、および GSI を次のように使う。

| エンティティ | PK | SK | 主な属性 |
|---|---|---|---|
| API_Client 設定 | `CLIENT#<client_id>` | `PROFILE` | 許可する操作、保持期間、流量の上限、流量キー、署名用シークレットの参照 |
| Generation_Job | `CLIENT#<client_id>#OWNER#<owner_id>` | `JOB#<created_at>#<job_id>` | 状態、入力、適用した Style_Parameters、親 Job_ID、Correlation_ID、モデル識別子、比較対象の Candidate_ID、`deleted_at`、`ttl` |
| Candidate | `CLIENT#<client_id>#OWNER#<owner_id>` | `CAND#<created_at>#<candidate_id>` | 本文、ハッシュタグ、文字数、警告、反映状況、変更一覧、Event_Ref、Platform、`deleted_at`、`ttl` |
| Idempotency 記録 | `CLIENT#<client_id>#IDEM#<key>` | `IDEM` | 操作の種類、リクエスト本文のハッシュ、Job_ID、状態、`ttl`（24 時間） |
| 日次カウンタ | `CLIENT#<client_id>` | `QUOTA#<jst_date>` | 作成数、`ttl` |

GSI。

- **GSI1（Job_ID / Candidate_ID による取得）**: GSI1PK = `JOB#<job_id>` または `CAND#<candidate_id>`。Owner を知らない取得（要件 2.6、8.4）のために使い、取得後に `client_id` の一致を確かめる。
- **GSI2（Event_Ref での比較対象の取得、要件 11）**: GSI2PK = `CLIENT#<client_id>#OWNER#<owner_id>#EVENT#<event_ref>`、GSI2SK = `<created_at>#<candidate_id>`。

Message_History の検索（要件 8）は、基本となる `PK = CLIENT#..#OWNER#..` を `SK begins_with "CAND#"`、`ScanIndexForward=false`（新しい順）で引く。Platform・Event_Ref・キーワードは `FilterExpression`（`contains` を含む）で絞る。並びの安定（要件 8.5）は、SK に `created_at`＋`candidate_id` を入れて保つ。ページのカーソルは、`LastEvaluatedKey` に API_Client・Owner_ID・検索条件を加えて署名した文字列にし、改ざんと他者のデータへの流用を防ぐ（要件 8.9）。

### 主な値オブジェクト

- **Result_Envelope**: Job_ID、親 Job_ID、状態、Message_Type、Generation_Mode、Platform、適用した Style_Parameters、適用した Proofread_Level、使った Reference_Message、Candidate の一覧、警告、エラー（エラーコード・説明文・retryable）、Correlation_ID、作成日時、更新日時。同期・取得・（次版以降）コールバック・Completion_Event で同じ形にする（要件 17.3）。
- **Candidate**: Candidate_ID、本文、ハッシュタグの一覧、文字数、警告の一覧、反映状況（from_bullets）、変更一覧（proofread）。
- **エラー**: エラーコード、説明文、retryable。HTTP ステータスとの対応は後述。

### Platform_Profile と Style_Preset（設定データ）

SSM Parameter Store に JSON で置き、コードを変えずに足せるようにする（要件 7.11、20.4）。Platform_Profile は文字数の上限・数え方・ハッシュタグの上限・URL の数え方を持つ。初版の Platform は X・Instagram・Facebook（要件 7.3、要確認）。

## Error Handling

### HTTP ステータスとエラーコードの対応

要件 14.1 の共通形式（`{ "error_code", "message", "retryable", "job_id?", "errors?" }`）で返す。retryable は要件 14.8 の規則で決める。

| 状況 | HTTP | エラーコード | retryable | 要件 |
|---|---|---|---|---|
| 認証なし・無効 | 401 | `unauthorized` | false | 1.2 |
| 権限なし | 403 | `forbidden` | false | 1.4 |
| 入力の検証失敗 | 400 | `invalid_request` | false | 14.2 |
| 未対応の値 | 400 | `unsupported_value` | false | 14.4 |
| 未対応の Delivery_Mode | 400 | `unsupported_delivery_mode` | false | 17.2 |
| 未知の Style_Preset | 400 | `unknown_style_preset` | false | 6.9 |
| 参照先が見つからない | 400 | `reference_not_found` | false | 9.5 |
| 本文過大 | 413 | `request_too_large` | false | 14.7 |
| Job/Candidate が見つからない | 404 | `not_found` | false | 2.7、8.11、10.6 |
| 親 Job が succeeded でない | 409 | `parent_job_not_succeeded` | 元が queued/processing なら true | 10.7、14.8 |
| 冪等キーの衝突 | 409 | `idempotency_key_conflict` | false | 15.7 |
| 文字数の上限を満たせない | 422【要確認】 | `length_limit_unmet` | false | 7.10 |
| 新しい案が作れない | 422【要確認】 | `no_new_candidate` | false | 11.6 |
| 入力・出力が Content_Policy 違反【あとで】 | 422【要確認】 | `content_policy_violation` | false | 13.2、13.4 |
| 内容の検査ができない【あとで】 | 503 | `content_check_unavailable` | true | 13.7 |
| 生成モデルが使えない | 503 | `model_unavailable` | true | 14.5 |
| 1 秒あたりの流量超過 | 429 | `rate_limit_exceeded` | true | 22.3 |
| 1 日あたりの上限超過 | 429 | `daily_quota_exceeded` | false | 22.4 |
| 同期のタイムアウト | 504 | `timeout` | true | 16.5 |

【あとで】の 2 つのエラーコードは、初版では Content_Policy を素通りにするため実際には発生しない。OpenAPI 定義には予約しておき、あとで Guardrails を有効にしたときに使う（要件 17.6 の「追加だけで拡張」に沿う）。

### 失敗した Generation_Job の扱い

failed にした Generation_Job は、同期レスポンスで返すエラーと同じエラーコード・retryable を Result_Envelope に持ち、Job_ID で取得できる（要件 14.9、16.6）。同期の接続が切れても処理は続け、結果を記録する（要件 16.8）。

### 生成モデルと内容の検査の障害

Bedrock の一時的な障害は 503・`model_unavailable`・retryable=true（要件 14.5）。Guardrails が判定を完了できないときは、安全側に倒して failed・503・`content_check_unavailable`・retryable=true（要件 13.7）。どちらも Rails_Job は retryable を見て再試行できる。内容の検査は初版では作らない（素通り）ため、`content_check_unavailable` はあとで Guardrails を有効にしてから起きる。

## Testing Strategy

テストは、AWS に依存しないドメイン層のプロパティベーステスト（下記「Correctness Properties」）を中心に置き、AWS との結合は例とスモークで確かめる。

- **プロパティベーステスト（Hypothesis、Python）**: ドメイン層の純粋な関数に対して行う。校正の変更一覧の適用、文字数の数え方、スタイルの解決、日時・URL の照合、重複の判定、冪等性の判定、エラーの対応表、ページングを対象にする。各プロパティは最低 100 回の例で試す（Hypothesis の `max_examples=100` 以上）。
- **例とエッジのテスト（pytest）**: 認証・権限の各ステータス、Content_Policy 違反の分類、Platform ごとの制約、各エラーコードの応答を、代表的な入力で確かめる。
- **結合テスト**: DynamoDB Local または moto でリポジトリと冪等性の制御を確かめる。Bedrock と Guardrails は偽実装（port の差し替え）で確かめ、実物は限られた回数のスモークで確かめる。
- **契約テスト**: OpenAPI 3 の定義に対して、リクエストの検証とレスポンスの形が一致することを確かめる（要件 17.7）。
- **インフラのテスト**: CDK のスナップショット／アサーションで、暗号化・TTL・Usage Plan・統合タイムアウト・マルチ AZ の設定を確かめる（要件 21、22、24）。AZ 障害（要件 24.5）は、設計上サーバーレスが複数 AZ にまたがることで満たし、結合テストではなく設計の確認とする。
- **Verification_Toolkit による端から端の確認（要件 26）**: Mock_Model で起動した Message_API に対して、Ruby の Sample_Client と Test_Scenario を実行し、HTTP の入り口から応答までを外部接続なしで確かめる。CI でも実行する。これにより、PDF を AI で処理するツールで手作業の検証が大変だった反省をふまえ、Rails_App を用意せずに動作を確かめられる。
- **プロパティと例の使い分けの根拠**: 次節の prework の分類に従う。生成モデルの出力そのものの良し悪し（文章の質）はプロパティにできないため、偽実装で後処理の不変条件を確かめ、実モデルはスモークにとどめる。

## Correctness Properties

prework の分類で PROPERTY とした受け入れ基準から、同じ性質をまとめ、ドメイン層の純粋な関数に対するプロパティを導いた。各プロパティは Hypothesis で最低 100 回の例で試す。生成モデルの出力そのものに依存する基準（SMOKE）と、AWS との結合に依存する基準（INTEGRATION）は、ここには含めず、テスト戦略の例・結合・スモークで確かめる。

各プロパティは、1 つの property test に対応させる（tasks.md で 1 対 1 に結ぶ）。

### Property 1: 校正の変更一覧の適用は校正後の本文に一致する（往復・参照モデル等価）

∀ Draft_Message d と、d に対して生成した変更一覧 c について、`apply_changes(d, c)` は校正後の本文に等しく、各変更 c_i の `before` は d の `[start, end)` の部分文字列（コードポイント単位）に等しく、変更どうしの範囲は重ならない。空の変更一覧では `apply_changes(d, []) == d`。
**Validates: Requirements 5.3, 5.5, 5.6, 5.9**

### Property 2: 文字数と入力長はコードポイントで数える

∀ 文字列 s（絵文字・結合文字・サロゲートを含む）について、`count_code_points(s)` は Python の `len(s)` に一致し、Platform_Profile の URL 置換を除いた本文の数え方は、本文全体に数え方を適用した値に一致する。入力長の上限・下限の判定は、バイト数や書記素ではなくコードポイント数で行う。
**Validates: Requirements 7.4, 14.10**

### Property 3: Style_Parameters の解決は優先順と全項目性を満たす

∀ Style_Preset p、個別指定 o、既定 d について、`resolve_style` の結果は 6 項目すべてに値を持ち、各項目の値は「個別指定があればその値、なければ Preset（Preset 省略時は既定）の値」に等しい。ハッシュタグ数が Platform の上限を超える場合は上限に丸め、丸めたことを示せる。
**Validates: Requirements 6.3, 6.4, 6.5, 6.10, 7.13**

### Property 4: 日時・URL の照合は定めた規則どおりに一致・不一致を判定する（メタモルフィック）

∀ 本文 b と Event_Info e について、`find_consistency_warnings(b, e)` は次を満たす。(a) e のタイムゾーンで表した同じ日時を b に書くと不一致警告が出ない。(b) 年を省いた同じ月日、午前・午後を 24 時間制に直した同じ時刻は一致とみなす。(c) スキームとホスト名の大文字小文字だけが違う同じ URL は一致とみなし、パス以降が 1 文字でも違えば不一致。(d) e に同種の値がなければ不一致警告を出さない。(e) e に開始日時や URL があり b にそれがなければ記載漏れ警告を出す。
**Validates: Requirements 12.2, 12.3, 12.4, 12.5, 12.8, 12.9**

### Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない（idempotence）

∀ リクエスト r と Idempotency_Key k について、k で r を 1 回処理した後、同じ k と同じ本文で再送しても、新しい Generation_Job は作られず、応答は最初の結果の状態に応じて決まる（succeeded は同じ結果・200、retryable=false の failed は同じエラー、queued/processing は 202）。同じ k で本文が 1 項目でも異なれば 409・`idempotency_key_conflict`。項目の並び順と空白だけの違いは同じ本文とみなす。
**Validates: Requirements 15.3, 15.4, 15.5, 15.7**

### Property 6: Generation_Job の状態遷移は許された向きだけに起きる

∀ 操作の列について、Generation_Job の状態は常に {queued, processing, succeeded, failed} のいずれか 1 つであり、遷移は queued→processing、queued→failed、processing→succeeded、processing→failed の 4 通りだけに起きる。succeeded と failed からの遷移は起きない。
**Validates: Requirements 2.3, 2.4**

### Property 7: エラー応答の共通形式と retryable の対応は一貫する

∀ エラー応答について、HTTP ステータスが 4xx または 5xx のとき、本文は `error_code`・`message`・`retryable` を持ち、`error_code` は OpenAPI 定義に列挙した値のいずれかである。`retryable=true` となるのは、429（`daily_quota_exceeded` を除く）、503、504、および元が queued/processing のときの `parent_job_not_succeeded` のときだけで、それ以外は false である。
**Validates: Requirements 14.1, 14.8, 10.7**

### Property 8: Message_History の検索は並び・フィルタ・被覆を満たす（往復）

∀ Candidate の集合と検索条件について、結果は作成日時の新しい順に並び、同時刻は安定な順で並ぶ。指定した条件（Platform・Event_Ref は完全一致、作成日時は両端を含む範囲、キーワードは本文の部分一致）をすべて満たす Candidate だけを返す。カーソルで最後のページまでたどると、条件に合う Candidate がちょうど 1 回ずつ現れ、重複も漏れもない。
**Validates: Requirements 8.5, 8.8, 8.10**

### Property 9: Owner・API_Client による区分は保たれる

∀ 複数の (API_Client, Owner_ID) の組のデータについて、ある組での取得・検索・参照・再生成・比較対象の選択・削除は、その組に属するデータだけを対象にする。Owner_ID が同じ値でも、API_Client が異なれば混ざらない。
**Validates: Requirements 1.5, 1.6, 1.11, 8.1, 11.2, 8.12, 21.1**

### Property 10: 論理削除後の Candidate と Job はどの操作からも見えない

∀ Owner 単位の削除を受け付けた後、または Content_Policy 違反で除いた後の Candidate・Job について、Job_ID による取得は 404、Message_History の検索と Candidate の取得の結果に現れず、Reference_Message の指定は `reference_not_found`、比較対象の選択にも含まれない。
**Validates: Requirements 13.8, 21.7**

### Property 11: 件数の保存 — 返した Candidate と警告で示した件数の合計は指定した候補数に等しい

∀ generate・from_bullets のリクエストについて（偽の生成モデルを用いる）、返した Candidate の件数と、文字数・重複・Content_Policy で除いて警告に示した件数の合計は、指定した候補数（省略時 3）に等しい。proofread は候補数によらず Candidate 1 件。
**Validates: Requirements 3.5, 3.7, 5.1, 11.5**

### Property 12: 後処理の不変条件 — 返す Candidate は制約を満たす

∀ generate・from_bullets のリクエストについて（偽の生成モデルを用いる）、返すすべての Candidate は、文字数が Platform の上限以下、ハッシュタグ数が min(Style の指定, Platform の上限) 以下、本文が同一 Job 内と比較対象の案と（前後の空白を除いて）異なる、という不変条件を満たす。満たせない件は警告に移すか、1 件も残らなければ `length_limit_unmet` または `no_new_candidate` で failed にする。from_bullets では反映状況の件数と順序が Bullet_Points に一致する。
**Validates: Requirements 3.8, 4.3, 6.12, 7.5, 7.8, 11.3**

### Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

∀ 元の Generation_Job と再生成のリクエストについて、新しい Generation_Job の入力は、再生成で指定した項目はその値、指定しなかった項目は元の値（Message_Type を含む）に等しく、追加指示が加わる。親 Job_ID が記録される。元の Generation_Job の Result_Envelope と Candidate は変わらない。
**Validates: Requirements 10.1, 10.3, 10.9, 20.8**

### Property 14: 1 日あたりの作成数は境界で正しく拒否する

∀ 1 日の作成数の上限 q と、その日にすでに作成した数 n について、n < q なら Generation_Job を作成でき、n = q に達した後の新規作成は 429・`daily_quota_exceeded` で拒否される。数えるのは日本時間の暦日に作成した Generation_Job で、succeeded か failed かを問わない。
**Validates: Requirements 22.4, 22.5**

### Property 15: ログに秘密と利用者の内容を出さない

∀ リクエストとその処理について、出力するすべてのログに、認証情報・署名用シークレットの値（全体も一部も）と、Event_Info・Bullet_Points・Draft_Message・Reference_Message・自由記述のスタイル指示・追加指示・Candidate の本文の値が現れない。
**Validates: Requirements 23.2, 23.3**

### プロパティに向かない基準の扱い

- **生成モデルの出力に依存（SMOKE）**: イベント名をそのまま含める（3.1）、別イベントの事実を持ち込まない（9.6、12.1）、スタイル指示の反映（6.7、6.13）、素材中の指示文を素材として扱う（13.5）。偽の生成モデルで後処理の不変条件を確かめ、実モデルは限られた回数のスモークで確かめる。
- **AWS との結合（INTEGRATION）**: TLS（1.7）、流量制限のゲートウェイ挙動（22.3、22.7）、保持期間と削除のタイミング（21.5、21.6、21.10）、性能（16.3）、ヘルスチェックの応答（23.8、23.9）、メトリクス（23.4、23.7）、IaC と環境（24）。結合テストと CDK のテストで確かめる。運用者への通知（23.5）は初版では作らない。
- **次版・将来版（INTEGRATION）**: コールバック（18）、Pub/Sub（19）、Positive_Rating（25）。初版では作らず、有効化後に確かめる。配信 ID の一意性と再送時の同一配信 ID、Positive_Rating の記録の冪等性は、実装時にプロパティ化できる。
