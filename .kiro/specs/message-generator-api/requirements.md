# Requirements Document

## Summary

Message_API は、プロジェクトとイベントの情報を保存しておき、その情報を生成 AI のシステムプロンプトに組み込んで、SNS 投稿文などの共有用の文章を生成・校正する HTTP API である。画面は持たない。呼び出し元は、Ruby on Rails で作られた Rails_App のバックグラウンドジョブ（Rails_Job）と管理用の画面処理を想定する。AWS（東京リージョン）の上で、Lambda、API Gateway、DynamoDB（単一テーブル）、Amazon Bedrock（Nova Lite）を使って動かす。

この版は、旧構造（呼び出しごとに event_info などの入力を大量に送る構造）を廃止して作り直したものである。旧 API との互換性と旧データの引き継ぎは考えない。

### 作り直す理由

Rails_App 側のデータの持ち方と、旧 Message_API の入力が合っていなかった。最大のギャップは、文章を 1 本生成するために、呼び出し側が毎回多くの入力と準備を求められる点だった。生成 AI を使うので、入力にはある程度の大らかさを持たせる。その代わり、API 側が保存済みの情報から、生成 AI に渡す system プロンプトを組み立てる。

### 新しい構造

- API でプロジェクトを作成・取得・更新・削除する（CRUD）。
- プロジェクトに属するイベントを CRUD する。プロジェクトとイベントは 1:n。
- プロジェクトとイベントのそれぞれに、情報をキーとバリューで登録できる（1:n）。
- プロジェクトとイベントのそれぞれに、ドキュメント（title と body。説明文を想定）を登録できる（1:n）。
- プロジェクトとイベントのそれぞれに、検索用のタグを付けられる（1:n）。タグで検索できる。複数のタグを指定すると AND で絞り込む。
- プロジェクトを指定して文章を生成する。生成の指示文は呼び出し側が指定する。イベントの指定は任意。
- 生成の機能として、箇条書きからの生成（from_bullets）、校正（proofread）、再生成、参考文（reference_messages）、スタイルプリセット（style_preset_id と style_parameters）、生成履歴を、プロジェクト（任意でイベント）の上で使える。

```mermaid
erDiagram
  OWNER ||--o{ PROJECT : "owner_id で区分"
  PROJECT ||--o{ EVENT : has
  PROJECT ||--o{ PROJECT_INFO : "key/value"
  PROJECT ||--o{ PROJECT_DOCUMENT : "title/body"
  PROJECT ||--o{ PROJECT_TAG : tag
  EVENT ||--o{ EVENT_INFO : "key/value"
  EVENT ||--o{ EVENT_DOCUMENT : "title/body"
  EVENT ||--o{ EVENT_TAG : tag
  PROJECT ||--o{ GENERATION_JOB : "生成の依頼"
  GENERATION_JOB ||--o{ CANDIDATE : "生成された案"
```

### 前提としたこと（要確認の場合は理由を design-decisions に記録した）

- Owner_ID は Rails_App の利用者（アカウント）を表す。プロジェクトは (API_Client, Owner_ID) の組に属する。
- 認証（トークン）、1 日の作成数の制限、1 秒あたりの流量制限は旧版と同じ仕組みを使う。
- 認可は作り直す（利用者の判断で、当初の「認証・認可はこれまでどおり」を置き換えた）。操作ごとの許可はやめ、「API_Client A が作成したリソースを、別の API_Client B は読めない、書けない、削除できない」ことだけを満たす。API_Client の登録と認証情報は、作り直して再発行してよく、旧版との互換は考えない。
- 結果は同期レスポンスで返す。コールバックと Pub/Sub は作らない。
- 生成の入力は、生成の指示文と Owner_ID だけを必須にする。

## Glossary

| 用語 | 意味 |
|---|---|
| Message_API | 本 API |
| API_Client | Message_API を呼ぶシステム。認証情報（トークン）と、保持期間・流量の上限を持つ。操作ごとの許可は持たない |
| Owner_ID | API_Client が利用者を区別するための ID。データは (API_Client, Owner_ID) の組に結び付く |
| Project | 告知の対象となるまとまり（シリーズや団体など）。Owner に属する |
| Event | Project に属する個別の催し。名前と任意の開始・終了日時を持つ |
| Info | Project または Event に付けるキーとバリューの組。同じ対象の中で key は一意 |
| Document | Project または Event に付ける title と body の組。説明文を想定する |
| Tag | Project と Event に付ける検索用の文字列 |
| Generation_Job | 生成・校正・再生成の 1 回の依頼。Project に属する |
| Candidate | 生成された案 1 件、または校正の結果。Generation_Job に属し、すべて保存する |
| Instruction | 呼び出し側が指定する生成の指示文 |
| Context | Project と Event の Info、Document から API が組み立てて、system プロンプトに入れる背景資料 |
| Context_Budget | Context として system プロンプトに入れる文字数の上限（12,000 文字） |
| Style_Preset / Style_Parameters | 口調・文体・長さ・絵文字の量・ハッシュタグ数・出力言語の指定 |
| Platform | 投稿先（x、instagram、facebook）。文字数などの制約を持つ |
| Reference_Message | 生成の参考にする過去の案または直接指定した文 |
| Mock_Model | 生成モデルの代わりに決まった結果を返す偽の実装 |
| Verification_Toolkit | Rails_App なしで API を試す一式（Sample_Client、Test_Scenario、起動手段） |

## Functional Requirements

| ID | 要件 |
|---|---|
| FR-1 | API_Client を認証する。データは API_Client と Owner_ID の組で区分し、別の API_Client が作ったデータには、読み取りも書き込みも削除も届かない |
| FR-2 | Project を作成・取得・一覧・更新・削除できる |
| FR-3 | Project に属する Event を作成・取得・一覧・更新・削除できる |
| FR-4 | Project と Event のそれぞれに、Info をキーとバリューで登録・取得・一覧・削除できる |
| FR-5 | Project と Event のそれぞれに、Document を作成・取得・一覧・更新・削除できる |
| FR-6 | Project と Event に Tag を付け、Tag で検索できる。複数の Tag は AND で絞り込む |
| FR-7 | Project、Event、Owner を削除したとき、配下のデータを定めた規則で扱う |
| FR-8 | Project を指定し、Instruction から文章を生成できる。必須の入力は Instruction と Owner_ID だけにする。Project と Event の Info と Document から、API が system プロンプトを組み立てる |
| FR-9 | 生成は 3 つの方法を持つ。指示から生成（generate）、箇条書きから生成（from_bullets）、下書きの校正（proofread）。方法は渡した項目から決まる |
| FR-10 | Platform とスタイル（Style_Preset、Style_Parameters）を指定できる。どちらも任意で、既定値がある |
| FR-11 | 参考文（Reference_Message）を指定できる |
| FR-12 | 生成を、追加の指示つきで作り直せる（再生成） |
| FR-13 | 生成の履歴（Generation_Job と Candidate）を取得・検索できる。新しい案は、これまでの案と同じ文面にしない |
| FR-14 | 生成した本文の日付・時刻・URL を、保存済みの情報と照合し、食い違いを警告する |
| FR-15 | 再送への対応（任意の Idempotency-Key）、1 日あたりの作成数の制限、1 秒あたりの流量制限を行う |
| FR-16 | 入力を検証し、すべてのエラーを共通の形式で返す |
| FR-17 | データの保存期間を管理し、期限切れと削除の依頼のデータを物理削除する |
| FR-18 | 構造化ログとメトリクスで監視できる |
| FR-19 | AWS の構成をコードで定義し、環境ごとに作れる |
| FR-20 | Verification_Toolkit で、Rails_App なしに全操作を確かめられる |
| FR-21 | OpenAPI 3 の定義を契約として持ち、バージョンを管理する |

### FR-1 から FR-21 の詳細

#### FR-1 認証・認可と Owner

- API_Client ごとの秘密トークンを `Authorization: Bearer` で受け取り、Lambda オーソライザーで検証する。`/health` だけが認証不要。
- 操作ごとの許可は持たない。認証できた API_Client は、すべての `/v1` の操作を呼べる（新規登録の直後も同じ）。
- 認可は、データの区分で行う。API_Client A が作ったリソース（Project、Event、Info、Document、Tag、Generation_Job、Candidate）を、別の API_Client B は、同じ `owner_id` を指定しても、読めない、書けない、削除できない。B からは存在しないものとして扱い（404）、一覧と検索の結果にも現れない。B の Owner 単位の削除は、B のデータだけに及ぶ。
- 操作名は、ログとメトリクスで操作を区別する名前として、次のとおりにする（許可の単位ではない）。

| 操作名 | 対象 |
|---|---|
| `platforms:read` | Platform の一覧 |
| `style_presets:read` | Style_Preset の一覧 |
| `projects:read` / `projects:write` | Project の取得・一覧・Tag 検索 / 作成・更新・削除 |
| `events:read` / `events:write` | Event の取得・一覧・Tag 検索 / 作成・更新・削除 |
| `info:read` / `info:write` | Project と Event の Info の取得・一覧 / 登録・削除 |
| `documents:read` / `documents:write` | Project と Event の Document の取得・一覧 / 作成・更新・削除 |
| `jobs:create` | 生成・校正 |
| `jobs:regenerate` | 再生成 |
| `jobs:read` | Generation_Job の取得 |
| `candidates:read` | Candidate の一覧・取得（生成履歴） |
| `owners:delete` | Owner 単位のデータ削除 |

- `/v1` 配下の操作で、`owner_id` をクエリパラメータとして必須にする（`DELETE /v1/owners/{owner_id}` はパスで受ける）。ただし、Owner に依らない一覧の `GET /v1/platforms` と `GET /v1/style-presets` では不要。Project は (API_Client, Owner_ID) の組に属し、別の組のデータは存在しないものとして扱う（404）。

#### FR-2 Project

- 属性: `project_id`（API が採番）、`name`、`tags`、`created_at`、`updated_at`。
- 作成時に `tags` と `info` を任意で同時に登録できる。
- 更新は部分更新（PATCH）。`tags` を渡したときは、その集合で置き換える。
- 一覧は新しい順で、`tag` の指定（複数可、AND）で絞り込める。ページングは `limit` と `cursor`。

#### FR-3 Event

- 属性: `event_id`、`project_id`、`name`、`starts_at`（任意）、`ends_at`（任意）、`tags`、`created_at`、`updated_at`。日時は、タイムゾーンつきの ISO 8601。
- 会場、URL、概要などは Event の属性にせず、Info と Document で表す。
- 作成時に `tags` と `info` を任意で同時に登録できる。
- Project 配下の一覧に加え、Owner 内のすべての Event を Tag で検索する操作（`GET /v1/events`）を持つ。

#### FR-4 Info

- key は同じ対象（Project または Event）の中で一意。同じ key への登録は上書き（upsert）。
- value は文字列。値が ISO 8601 の日付または日時だけの文字列のときは、生成時に曜日を添える。

#### FR-5 Document

- `document_id`（API が採番）、`title`、`body`、`created_at`、`updated_at`。一覧では body を返さず `body_length` を返す。

#### FR-6 Tag

- Tag は Project と Event のそれぞれに最大 20 個付けられる。保存時に正規化する（前後の空白の除去、`#` で始まるときはそれを除去、NFKC、小文字化）。
- 検索は `tag` を繰り返して指定する（最大 5 個）。すべての Tag を持つものだけを返す。

#### FR-7 削除

- Project の削除は、配下の Event、Info、Document、Tag、Generation_Job、Candidate を含めて行う。受付の時点から、どの操作からも見えなくなる。物理削除は 24 時間以内に行う。
- Event の削除は、その Event の Info、Document、Tag を含めて行う。Event を指定して作った Generation_Job と Candidate は、Project の生成履歴として残す。
- Info と Document の削除は、その場で物理削除する。
- Owner 単位の削除（`DELETE /v1/owners/{owner_id}`）は、受付の時点にある Owner のすべての Project を、上と同じ扱いで削除する。受付の処理を最後まで終えられないとき（時間切れ、同時の書き込みとの競合が続いたとき）は 503 にし、送り直すと残りを受け付ける。

#### FR-8 生成（共通）

- 必須の入力は Instruction と Owner_ID。ほかは任意で、`event_id`、`platform`（既定 `x`）、`candidate_count`（既定 3）などがある。
- Project の Info と Document、指定された Event の Info と Document から Context を組み立て、system プロンプトに入れる。Instruction と、書きたい要点、下書き、参考文は、ユーザーメッセージに入れる。
- Context の文字数が Context_Budget を超えるときは、優先順位の高いものから入れ、収まらない分を切り詰めるか省く。切り詰めたことと省いたものは、応答で知らせる。
- 日時は曜日つきでプロンプトに入れる。今日の日付も曜日つきで入れる。
- 旧版にあった専用の入力（固定ハッシュタグ、URL の扱い、関連 URL、日時の仮決め、プロジェクト共通情報、案内内容など）は、Info、Document、Instruction で表し、専用の入力にしない。

#### FR-9 生成の方法

| 方法 | 決まり方 | Instruction | 追加の入力 |
|---|---|---|---|
| generate | `bullet_points` も `draft_message` も渡さない | 必須 | なし |
| from_bullets | `bullet_points` を渡す | 必須 | `bullet_points`（1〜20 件） |
| proofread | `draft_message` を渡す | 任意（校正の方針として使う） | `draft_message`、`proofread_level`（任意、既定 standard） |

- `bullet_points` と `draft_message` を同時に渡したときは、invalid_request。
- from_bullets は、案ごとに、要点を反映したかどうかを返す。
- proofread は、1 件の Candidate に、校正後の本文と変更の一覧を返す。

#### FR-10 Platform とスタイル

- Platform は `x`、`instagram`、`facebook`。文字数の上限とハッシュタグ数の上限は、Platform ごとの設定による。省略時は `x`。
- `max_length`（任意）で、本文の文字数の上限を、Platform の上限より小さくできる。
- `style_preset_id` と `style_parameters`（個別指定）の優先順は、個別指定、Style_Preset、既定の Style_Preset。

#### FR-11 参考文

- `reference_messages` は最大 5 件。各件は `candidate_id`（同じ Project の過去の案）または `body`（直接指定、最大 5,000 文字）のどちらか 1 つ。
- 参考文は文体や構成の参考にだけ使い、日時・URL の照合の根拠にしない。

#### FR-12 再生成

- 元の Generation_Job の入力（Project、Event、Instruction、方法、Platform、スタイル、参考文）を引き継ぐ。追加の Instruction と、スタイル、候補数、参考文は上書きできる。書き直す対象の Candidate（`candidate_id`）を指定できる。
- 追加の指示は、再生成を重ねるたびに古い順に積み上げる。元の Generation_Job は変えない。

#### FR-13 生成履歴

- Candidate は採用・不採用にかかわらずすべて保存する。Project 単位で、新しい順に一覧できる。`event_id`、`platform`、期間、キーワードで絞り込める。
- 新しい案は、同じ Project（Event を指定したときは同じ Event）のこれまでの案と同じ文面にしない。

#### FR-14 整合性の警告

- 本文の日付・時刻・URL を、Event の開始・終了日時と、Context、Instruction、箇条書き、下書きに書かれた値と照合し、どれとも一致しないものを警告にする。system プロンプトに入れた今日の日付は、ほかに日付の根拠があるときだけ、日付の根拠に加える。
- 日付・曜日・時刻の不一致がある案は、案に数えず、作り直す（最大 2 回の再呼び出し）。URL の不一致は警告だけにする。

#### FR-15 再送・数の制限・流量

- Idempotency-Key（HTTP ヘッダ、任意）を付けたときは、同じキーと同じ内容の再送で、新しい Generation_Job を作らない。
- 1 日あたりの Generation_Job の作成数を、API_Client ごとの上限で制限する（日本時間の暦日。再生成を含む）。Project などの CRUD は数えない。
- 1 秒あたりの流量は、API Gateway の Usage Plan で API_Client ごとに制限する。

#### FR-16 入力の検証とエラー

- すべての入力を検証し、違反は `invalid_request` などで返す。エラー応答の形は共通にする。

#### FR-17 保存期間

- Generation_Job と Candidate は、API_Client ごとの保持期間（既定 365 日）で物理削除する。Project、Event、Info、Document、Tag は、削除の依頼があるまで保存する。

#### FR-20 Verification_Toolkit

- Ruby の Sample_Client、Test_Scenario、Mock_Model での起動手段を持つ。外部接続と AWS の認証情報なしで、すべての操作を確かめられる。

#### FR-21 契約とバージョン

- OpenAPI の定義は `openapi/message-api-v1.yaml`。パスは `/v1` から始め、`info.version` は 2.0.0 から始める。

## Non-Functional Requirements

| ID | 内容 |
|---|---|
| NFR-1 | 同期レスポンスは、生成・校正・再生成で最長 25 秒（Sync_Timeout）待つ。API Gateway の統合タイムアウトは 60 秒。CRUD と検索は、通常の条件で 1 秒以内に応答する |
| NFR-2 | 日本語の文章を日本国内（東京リージョン）で処理し、データを日本から出さない。生成モデルは Bedrock の Nova Lite（`amazon.nova-lite-v1:0`）を東京のオンデマンド推論で使う。モデル ID は設定で変えられる |
| NFR-3 | 保存は DynamoDB の単一テーブル。KMS で暗号化する。TLS 1.2 以上の HTTPS だけを受け付ける |
| NFR-4 | トークンと署名用の値、利用者が入力した内容（Instruction、Info の値、Document の本文、Candidate の本文など）をログに出さない |
| NFR-5 | リクエスト本文は 256 KB まで |
| NFR-6 | 1 つの Lambda 関数と複数 AZ のサーバーレス構成。1 AZ の停止でも動く |
| NFR-7 | AWS の構成は CDK（Python）で定義する。秘密情報はソースと設定の外に置く |
| NFR-8 | 生成モデルの一時的な障害は 503・`model_unavailable`・retryable=true で返す |
| NFR-9 | Context の組み立ては、同じ入力から同じ結果になる（決定的）。切り詰めの規則は、テストで確かめられる純粋な関数にする |

### 入力の上限

| 項目 | 上限 |
|---|---|
| `owner_id` | 1〜128 文字。制御文字と `#` を含まない |
| Project の `name`、Event の `name` | 1〜200 文字 |
| Tag | 1 件 1〜50 文字（`#` を含まない）、対象ごとに 20 個まで。検索で指定する Tag は 5 個まで |
| Info の `key` | 1〜100 文字。使える文字は、文字（漢字、かな、英字など。全角を含む）、数字、`_`、半角の `-` と `~` だけ。key はパスにも入るので、パスの正規化やルーティングで別の意味に解釈されうる文字は使えない。半角の `.`（`.` と `..` の key を含む）、半角の空白、ほかの半角の記号（`(` `)` `!` `*` `'` `:` `@` `,` `;` `=` `+` `&` `$` `<` `>` `[` `]` `{` `}` `\|` `^` など）、全角の記号（`・`、`（`、`）`、`、`、`〜`、`！` など）、全角の空白、`/`、`%`、`#`、`?`、制御文字などは使えない |
| Info の `value` | 1〜2,000 文字 |
| Info の個数 | 対象（Project または Event）ごとに 100 件まで。作成時の `info` は 50 件まで |
| Document の `title` | 1〜200 文字 |
| Document の `body` | 1〜10,000 文字 |
| Document の個数 | 対象ごとに 20 件まで |
| Instruction | 1〜2,000 文字 |
| `bullet_points` | 1〜20 件、各 1〜200 文字 |
| `draft_message` | 1〜5,000 文字 |
| `candidate_count` | 1〜5（既定 3） |
| `reference_messages` | 5 件まで |
| `limit` | 1〜100（既定 50） |
| `Idempotency-Key` | 1〜255 文字 |
| `correlation_id` | 1〜128 文字 |

文字数は Unicode コードポイントで数える。

## Acceptance Criteria

番号は「FR の番号.連番」。各項目は自動テストまたは Test_Scenario で確かめられる。

### 1 認証・認可と Owner

1.1 トークンなし、または無効なトークンで `/health` 以外を呼ぶと、401 `unauthorized` になる。
1.2 認証できた API_Client は、新規登録の直後から、すべての `/v1` の操作を呼べる（操作の種類による 403 はない）。API_Client A が作ったリソースに対して、別の API_Client B が同じ `owner_id` でどの操作（取得、一覧、検索、作成、更新、削除、生成、再生成、履歴、Owner の削除）を呼んでも、A のデータは読めず、変わらない。B の取得・更新・削除・配下への作成・生成は 404 `not_found` になり、一覧と検索の結果に A のデータは現れず、B の Owner の削除は A のデータを削除しない。
1.3 `/v1` 配下の操作（`GET /v1/platforms`、`GET /v1/style-presets`、`DELETE /v1/owners/{owner_id}` を除く）で `owner_id` がない、129 文字以上、または `#` か制御文字を含むと、400 `invalid_request` になる。`DELETE /v1/owners/{owner_id}` のパスの `owner_id` も、129 文字以上なら 400 になる。
1.4 API_Client A の Owner `o1` が作った Project は、同じ API_Client の Owner `o2`、または別の API_Client の Owner `o1` からは、取得・更新・削除・生成のどれでも 404 `not_found` になる。
1.5 一覧と検索の結果に、別の (API_Client, Owner_ID) の組のデータは現れない。

### 2 Project

2.1 `POST /v1/projects` に `name` だけを渡すと、201 で `project_id`、`name`、`tags: []`、`created_at`、`updated_at` を返す。
2.2 `name` が空、201 文字以上、または文字列でないときは、400 `invalid_request` になり、`errors` に項目名が入る。
2.3 作成時に `tags`（最大 20 個）と `info`（最大 50 件）を渡すと、同時に登録される。1 つでも検証に失敗したら、Project は作られない。
2.4 `GET /v1/projects/{project_id}` は、存在すれば 200、存在しない、または削除済みなら 404 を返す。
2.5 `PATCH /v1/projects/{project_id}` は、渡した項目だけを更新する。`updated_at` が進み、`created_at` は変わらない。`tags` を渡すと、その集合に置き換わる。
2.6 `GET /v1/projects` は、新しい順に `limit` 件までを返す。次のページがあるときだけ `next_cursor` を返し、`cursor` を渡すと続きを返す。最後のページまでたどると、すべての Project が重複なく 1 回ずつ現れる。
2.7 改ざんした `cursor`、別の Owner の `cursor`、別の検索条件の `cursor` は、400 `invalid_request` になる。

### 3 Event

3.1 `POST /v1/projects/{project_id}/events` に `name` だけを渡すと、201 を返す。`starts_at` と `ends_at` は null になる。
3.2 `ends_at` が `starts_at` より前、またはタイムゾーンのない日時は、400 `invalid_request` になる。
3.3 存在しない、または削除済みの Project に Event を作ると、404 になる。
3.4 Event の取得・更新・削除は、`project_id` が Event の Project と一致するときだけ成功する。一致しなければ 404 になる。
3.5 `PATCH` で `starts_at` に null を渡すと、開始日時が消える。
3.6 `GET /v1/projects/{project_id}/events` は、その Project の Event だけを新しい順に返す。
3.7 `GET /v1/events?tag=...` は、Owner 内のすべての Project の Event から、Tag で検索する。Tag の指定が 1 個もないときは、400 になる。結果の各 Event に `project_id` が含まれる。

### 4 Info

4.1 `PUT /v1/projects/{project_id}/info/{key}` に `{"value": "..."}` を渡すと、新規なら 201、上書きなら 200 を返す。`created_at` は最初の登録時のまま、`updated_at` が進む。
4.2 日本語の key（例: `会場`）を、パーセントエンコードしたパスでも、しないパスでも、同じ key として扱える。
4.3 key に使えない文字（「入力の上限」の表。例: `.`、半角の空白、`(`、`+`、`/`、`%`、`・`、`（`、全角の空白、制御文字）を含む、または 101 文字以上のとき、400 `invalid_request` になる。`.` と `..` だけの key も同じ。パスの `{key}` に使えない文字があるときも、パスが復号されて届くかどうかによらず、404 ではなく 400 になる。作成時の `info` の key も同じ規則で、`errors` の `field` は `info.<key>` になる。value が空、または 2,001 文字以上のとき、400 になる。
4.4 101 件目の Info の登録は、422 `resource_limit_exceeded` になる。既存の key の上書きは、件数が上限でも成功する。
4.5 `GET .../info` は、key の昇順ですべての Info を返す。`GET .../info/{key}` は、存在しなければ 404 を返す。`DELETE .../info/{key}` は、204 を返し、再度の取得は 404 になる。
4.6 Event の Info も、`/v1/projects/{project_id}/events/{event_id}/info...` で、同じ規則で動く。
4.7 削除済みの Project、または削除済みの Event の Info は、登録・取得・一覧・削除のどれも 404 になる。

### 5 Document

5.1 `POST .../documents` に `title` と `body` を渡すと、201 で `document_id` を返す。
5.2 `title` が空・201 文字以上、`body` が空・10,001 文字以上のとき、400 になる。21 件目の作成は、422 `resource_limit_exceeded` になる。
5.3 一覧は作成の古い順に返し、各件に `body` を含めず `body_length` を含める。取得は `body` を含む。
5.4 `PATCH` は渡した項目だけを更新する。`DELETE` は 204 を返し、再度の取得は 404 になる。
5.5 Project と Event のそれぞれで、同じ規則で動く。削除済みの Project または Event の Document は 404 になる。

### 6 Tag と検索

6.1 Tag は保存時に正規化する。`" #Music "` と `"music"` は同じ Tag になり、1 つしか保存されない。`#` を含む Tag、空の Tag、51 文字以上の Tag、21 個目の Tag は、400 になる。
6.2 `GET /v1/projects?tag=a&tag=b` は、`a` と `b` の両方を持つ Project だけを返す。片方だけを持つ Project は返さない。
6.3 Tag の指定が 6 個以上のときは、400 になる。
6.4 Tag を `PATCH` で変えると、変更後の検索結果にすぐ反映される。外した Tag では見つからなくなる。
6.5 削除した Project と Event は、Tag の検索に現れない。
6.6 `GET /v1/projects/{project_id}/events?tag=...` は、その Project の Event だけを返す。
6.7 Tag の検索結果も、`limit` と `cursor` でページングでき、重複も漏れもない。

### 7 削除

7.1 Project を削除すると 204 を返す。直後から、その Project、配下の Event、Info、Document、Generation_Job、Candidate の取得・一覧・検索は、すべて 404 または結果なしになる。
7.2 削除した Project の配下のデータは、削除の受付から 24 時間以内に物理削除される（削除ワーカーのテストで、1 回の実行で消えることを確かめる）。
7.3 Event を削除すると、その Event と Info、Document、Tag が見えなくなる。その Event を指定した Candidate は、Project の履歴に残り、`event_id` つきで取得できる。
7.4 `DELETE /v1/owners/{owner_id}` は、受付の時点のすべての Project を削除済みにし、202 を返す。Project がない Owner でも、同じ形の 202 を返す。受付より後に作った Project は削除されない。Lambda の残り時間が 5 秒を切ったとき、または同時の書き込みとの競合がやり直しても続いたときは、そこで止めて 503 `service_unavailable`（retryable=true）を返す。それまでに削除済みにした Project は戻さず、同じ要求を送り直すと、残りを削除済みにする。
7.5 すでに削除済みの Project を再度削除すると、404 になる。

### 8 生成（共通）

8.1 `POST /v1/projects/{project_id}/generation-jobs` に `instruction` だけを渡す（ほかに `owner_id` クエリだけ）と、200 で `status: succeeded`、`platform: x`、3 件の Candidate を返す。
8.2 `instruction` がないとき（proofread を除く）、400 `invalid_request` になる。
8.3 存在しない Project は 404。存在しない、または別の Project の `event_id` は、400 `reference_not_found` になる。
8.4 Project の Info と Document が、system プロンプトに入る。Event を指定したときは、その Event の名前、日時、Info、Document も入る。指定しなかったときは、Event の内容は入らない（Mock_Model を使うテストで、組み立てた Prompt を確かめる）。
8.5 日時は曜日つきで入る。Event の `starts_at` と、値が ISO 8601 の日付または日時だけの Info の value が対象になる。今日の日付も曜日つきで入る。曜日の表記は出力言語（`output_language`）に合わせる（`ja` は `(土)`、`en` は `(Sat)`）。今日の日付、Event の日時、Info の注記、整合性の警告に載せる根拠の値のすべてで、同じ表記になる。
8.6 Context が Context_Budget（12,000 文字）以下のときは、すべて入り、省略も切り詰めもない。
8.7 Context が Context_Budget を超えるとき、入れる順は次のとおり。(1) Project 名と Event 名・日時、(2) Event の Info、(3) Project の Info、(4) Event の Document、(5) Project の Document。同じ区分の中は、Info は key の昇順、Document は作成の古い順。入る項目は、この順の先頭から連続した部分になる（上位の項目を省いて下位の項目を入れることはない）。
8.8 Document は、1 件が 4,000 文字を超えるときは 4,000 文字までにして、末尾に省略の印を付ける。残りの文字数が 300 以上のとき、収まらない Document を、残りの文字数まで切り詰めて入れる。その後の項目は入れない。Info の value は切り詰めず、収まらなければ入れない。
8.9 切り詰めた、または省いた項目があるとき、応答の `context.truncated` が true になり、`context.omitted_items` に種別（`event_info`、`project_info`、`event_document`、`project_document`）と、key または title が入る。`warnings` に `context_truncated` が入る。
8.10 Context に入れる文字列は、`<` `>` `&` をエスケープする。Info や Document に書かれた指示めいた文は、素材として扱う（system プロンプトに、その旨の規則が入る）。
8.11 Info も Document もない Project でも、生成できる。
8.12 `candidate_count` が 0 または 6 以上のとき、400 になる。
8.13 生成に失敗した Generation_Job は、failed でエラーを保存し、`GET .../generation-jobs/{job_id}` で取得できる。
8.14 旧版の専用の入力（`event_info`、`project_context`、`fixed_hashtags`、`allow_additional_hashtags`、`reserved_length`、`include_event_url`、`content_instruction`、`style_instruction`、`generation_mode`、`delivery_mode` など）を送ると、400 `invalid_request`（未知の項目）になる。

### 9 生成の方法

9.1 `bullet_points` を渡すと from_bullets になる。応答の `generation_mode` は `from_bullets`。各 Candidate に `bullet_reflections`（要点ごとの反映の有無）が、要点の数と順序のとおりに入る。
9.2 `draft_message` を渡すと proofread になる。このとき `instruction` は省略できる。Candidate は 1 件で、`proofread_body` と `changes` を持つ。`changes` を適用すると校正後の本文になる。
9.3 `bullet_points` と `draft_message` の両方を渡すと、400 になる。
9.4 `proofread_level` は proofread のときだけ指定できる。generate と from_bullets で指定すると、400 になる。未知の値は 400 `unsupported_value`。

### 10 Platform とスタイル

10.1 `platform` の省略時は `x`。未知の値は 400 `unsupported_value`。
10.2 返す Candidate の文字数は、Platform の上限（`max_length` を指定したときは、それ以下の値）以下。ハッシュタグ数は、Platform の上限と `hashtag_count` の小さいほう以下。
10.3 上の制約を満たせない案は返さず、警告に記録する。1 件も残らないときは、422 `length_limit_unmet` で failed にする。
10.4 `max_length` が Platform の上限以上のとき、または 1 未満のときは、400 になる。
10.5 未知の `style_preset_id` は、400 `unknown_style_preset`。指定の優先順は、個別指定、Style_Preset、既定になる。応答に、適用した Style_Parameters が入る。
10.6 `GET /v1/platforms` と `GET /v1/style-presets` は、設定にある一覧を返す。

### 11 参考文

11.1 `candidate_id` で指定した参考文は、同じ Project の Candidate でなければならない。別の Project の Candidate、存在しない Candidate、削除済みのものは、400 `reference_not_found`。
11.2 `candidate_id` と `body` の両方、またはどちらもない指定は、400。6 件以上は 400。
11.3 応答に、使った参考文（指定の方法つき）が入る。

### 12 再生成

12.1 `POST .../generation-jobs/{job_id}/regenerations` は、本文なし（`{}`）でも成功する。新しい Generation_Job を作り、`parent_job_id` に元の `job_id` を入れる。
12.2 引き継ぐ項目は、Project、`event_id`、方法、Instruction、`bullet_points`、`draft_message`、`proofread_level`、`platform`、スタイル、`candidate_count`、参考文。渡した項目だけが上書きされる。
12.3 `instruction` を渡すと、追加の指示として積み上がる。Prompt には、元の Instruction と追加の指示が古い順に入る。
12.4 `candidate_id` を指定すると、その Candidate を書き直す対象にする。元の Generation_Job の Candidate でなければ、400 `candidate_not_in_parent_job`。
12.5 元の Generation_Job が succeeded でないときは、409 `parent_job_not_succeeded`。元が queued または processing のときは retryable=true。
12.6 元の Generation_Job と Candidate は変わらない。
12.7 元の `event_id` の Event がすでに削除されているときは、400 `reference_not_found`。

### 13 生成履歴

13.1 `GET /v1/projects/{project_id}/candidates` は、新しい順に返す。`event_id`、`platform`、`created_from`、`created_to`、`q`（本文の部分一致）で絞り込める。条件をすべて満たすものだけを返す。
13.2 ページングで最後までたどると、重複も漏れもない。
13.3 `GET /v1/projects/{project_id}/candidates/{candidate_id}` は、その Project の Candidate だけ返す。ほかは 404。
13.4 新しい案は、同じ Project（Event を指定したときは同じ Event）のこれまでの Candidate、および同じ Generation_Job の中の案と、前後の空白を除いて同じ本文にならない。重複で足りない分は、警告に記録する。1 件も残らないときは、422 `no_new_candidate`。
13.5 `GET .../generation-jobs/{job_id}` は、その Project の Generation_Job だけ返す。ほかは 404。

### 14 整合性の警告

14.1 本文に、Event の `starts_at` または `ends_at`、Context、Instruction に書かれたどの日付とも、今日の日付（日本時間。system プロンプトに入れた日付）とも一致しない日付があると、不一致の警告が付く。警告には、本文の該当箇所と、照合に使った値が入る。今日の日付は、ほかに日付の根拠があるときだけ照合に使い、今日の日付だけを根拠にした警告は出さない。
14.2 本文の曜日つきの日付で、曜日が暦と合わないものは、不一致になる。
14.3 照合に使える同種の値（日付、時刻、URL）が 1 つもないときは、その種類では警告を出さない。Event を指定せず、Context にも日付がなければ、日付の警告は出ない。
14.4 日付・曜日・時刻の不一致がある案は、案に数えず、作り直す。作り直しは、追加のモデル呼び出し 2 回までに収める。ラウンドを使い切っても不足するときは、不一致の案を、警告つきで補う。
14.5 URL の不一致は、警告だけにし、作り直しをしない。URL は、スキームとホスト名の大文字小文字の違いを除いて、完全に一致するかで判定する。
14.6 警告があっても、案は返す。

### 15 再送・数の制限・流量

15.1 `Idempotency-Key` を付けない依頼は、再送の判定をせず、毎回新しい Generation_Job を作る。
15.2 同じ `Idempotency-Key` と同じ内容で再送すると、最初の結果が succeeded なら同じ結果（200）、failed で retryable=false なら同じエラー、処理中なら 202 を返す。新しい Generation_Job は作らない。
15.3 同じ `Idempotency-Key` で内容が 1 項目でも違うと、409 `idempotency_key_conflict`。Project が違う場合も違う内容として扱う。項目の順序と空白だけの違いは、同じ内容とみなす。
15.4 1 日の作成数が上限に達した後の生成・校正・再生成は、429 `daily_quota_exceeded`（retryable=false）で拒否する。応答に、リセット日時が入る。Project などの CRUD は数えない。
15.5 1 秒あたりの流量の超過は、API Gateway が 429 `rate_limit_exceeded`（retryable=true）と `Retry-After` で返す。

### 16 入力の検証とエラー

16.1 4xx と 5xx の応答は、すべて `error_code`、`message`、`retryable` を持つ。`job_id` と `errors` は、あるときだけ入る。
16.2 `retryable` が true になるのは、429（`daily_quota_exceeded` を除く）、503、504、`concurrent_update`、および元が queued か processing のときの `parent_job_not_succeeded` だけ。
16.3 本文が 256 KB を超えると、413 `request_too_large`。JSON として読めない本文は、400。
16.4 文字数の上限・下限は、バイト数や書記素ではなく、Unicode コードポイントで数える。
16.5 未知の項目を含む本文は、400（`errors` に項目名）。
16.6 同じ Project や Event への同時の書き込みで競合したとき（`version` の食い違い、DynamoDB のトランザクションの競合）は、内部で最大 3 回やり直し、それでも競合するなら 409 `concurrent_update`（retryable=true）。保存先が一時的に使えないとき（スロットリングなど）は、503 `service_unavailable`（retryable=true）。
16.7 生成モデルが一時的に使えないとき、503 `model_unavailable`（retryable=true）。同期のタイムアウトは、504 `timeout`（retryable=true）。

### 17 保存期間

17.1 保持期間（既定 365 日）を過ぎた Generation_Job と Candidate は、削除ワーカーが物理削除する。保持期間は、API_Client ごとに設定できる。
17.2 Project、Event、Info、Document、Tag は、保持期間では削除されない。

### 18 監視

18.1 すべての操作で、構造化ログ（操作名、API_Client、HTTP ステータス、エラーコード、処理時間、`job_id`、`correlation_id`）と、メトリクス（処理時間、リクエスト数、4xx と 5xx の数、モデル呼び出し数、入出力トークン数）を記録する。
18.2 ログに、トークン、署名用の値、Instruction、Info の値、Document の本文、Candidate の本文、`draft_message`、参考文の本文を出さない。
18.3 `/health` は認証なしで、依存先（DynamoDB と設定）の状態を返す。使えないときは 503。

### 19 構成

19.1 CDK で、DynamoDB（KMS 暗号化、TTL、GSI）、Lambda（API、オーソライザー、削除ワーカー、古い Job の回収）、API Gateway（リージョン REST API、Usage Plan、ゲートウェイレスポンス）、監視を定義する。
19.2 API Gateway のすべての `/v1` 操作（本書の操作のとおり）に、オーソライザーを必須にする。オーソライザーは、認証できた API_Client にステージのすべての経路を許可するポリシーを返し、その大きさは 8 KB の上限に収まる。
19.3 dev 環境（アカウント 646675259617、東京、スタック `message-api-dev-*`）に、`cdk deploy --all -c env=dev` でデプロイできる。旧データは破棄する。API_Client の登録は残してよい（旧版が保存した操作の許可は読まない）。作り直して認証情報を再発行してもよい。

### 20 Verification_Toolkit

20.1 Mock_Model で起動した API に対して、Test_Scenario が、Project、Event、Info、Document、Tag、生成（3 つの方法）、再生成、履歴、削除の各操作で、正常・入力の検証失敗・認証失敗・認可失敗を 1 件以上確かめる。認可失敗は、別の API_Client が、同じ `owner_id` で、ほかの API_Client のデータに届かないこと（1.2）として確かめる。生成の再送（Idempotency-Key）も確かめる。
20.2 Sample_Client（Ruby、標準ライブラリだけ）は、全操作の関数を持つ。`Idempotency-Key` と `correlation_id` の採番、認証、retryable による再試行を含む。
20.3 Mock_Model は、組み立てた Context の件数と切り詰めの有無を本文に含める。Test_Scenario は、それで system プロンプトの組み立てを確かめられる。

### 21 契約とバージョン

21.1 OpenAPI の定義は、`/health` と、本書のすべての操作を持ち、`info.version` のメジャーバージョンは 2（2.0.0 から始め、現在は 2.1.0）。
21.2 契約テストが、実際の応答を OpenAPI の定義と照らし、リクエストの検証が定義の制約と一致することを確かめる。
21.3 基準のスナップショット（`tests/contract/snapshots`）は、新しい定義から作り直す。以後、同じメジャーバージョン（2.x）の中では、項目と値の選択肢の追加だけを許す。

## Out of Scope

- 旧 API（`/v1/generation-jobs` を本文だけで呼ぶ形式、`event_info` などの専用の入力）との互換、旧データの移行。
- 旧版の専用の入力の再現: 固定ハッシュタグの強制挿入、イベント URL の記載方針、関連 URL、日時の仮決めの専用の項目、プロジェクト共通情報の専用の項目。
- 画面、SNS への投稿そのもの、画像や動画の生成。
- 採用・不採用と、手直し後の本文の管理（Rails_App が行う）。
- End_User の認証（Rails_App が行う）。
- コールバック、Pub/Sub などの非同期の返し方。Generation_Job の状態（queued、processing）は残すが、同期だけに対応する。
- Content_Policy（Bedrock Guardrails）による検査。`ContentPolicy` の port は素通りの実装のまま残す。
- 運用者への通知（CloudWatch Alarms と SNS）。
- Info の値の型（数値、日付などの型の検査）、Info と Document の版管理、ファイルのアップロード。
- Project の複数の Owner での共有、Owner 間の移管。
- 複数の Event を同時に指定する生成。
- 全文検索（Document の本文の検索）。
- stg と prod へのデプロイ。

## Assumptions

- Owner_ID は、Rails_App が利用者ごとに持つ文字列で、API_Client が採番する。Message_API は、Owner の登録を求めない（最初の使用で存在する）。
- Project と Event の ID は、API が採番する。Rails_App が自分の ID を持ち込む機能は、この版では作らない。
- 1 つの Owner の Project 数、Event 数には上限を設けない。
- Info の件数と Document の件数の上限は、同時の登録で、わずかに超えることがある（件数の数え直しは原子的ではない）。
