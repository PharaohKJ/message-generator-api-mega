# ユースケース
Message_API（2.1.0）の使い方を、ユースケースごとにまとめる。仕様は `.kiro/specs/message-generator-api/requirements.md`、呼び出しのコードは [TUTORIAL.html](../TUTORIAL.html)。
2.0.0 は、旧い構造（イベント情報を依頼のたびに渡す形）から作り直した。旧版との互換はない。
## 1. 基本の考え方
- 企画（Project）とイベント（Event）に、情報（key と value）と説明文を、あらかじめ登録しておく。
- 文章を作るときは、Project を指定して、指示文（`instruction`）だけを書く。登録した内容が背景資料として自動で使われる。
- 入力は大らかに受け付ける。Info の key に決まった項目名はなく、自由に名付けられる。説明文は文章のまま入れられる。
## 2. ユースケース
| # | ユースケース | 使う操作 |
|---|---|---|
| UC-1 | 企画の背景（店名、ハッシュタグ、方針）を 1 回だけ登録し、以後の生成で毎回渡さない | Project の作成（`info`）、`PUT /v1/projects/{project_id}/info/{key}`、説明文 |
| UC-2 | 同じ企画の中で、イベントごと（発売日、イベント当日、締切前日）に、告知を作る | Event の作成、`generation-jobs` の `event_id` |
| UC-3 | 投稿ごとに目的を変えて告知を作る（参加募集、リマインド、当日の案内） | `instruction` |
| UC-4 | 日時を、曜日つきで正しく本文に入れる。誤りは自動で作り直す | Event の `starts_at`、`ends_at`（曜日は自動で補う） |
| UC-5 | 公式のハッシュタグや URL を、情報として登録し、本文に反映する | Info（例: `ハッシュタグ`、`申込ページ`） |
| UC-6 | 箇条書きのメモから、投稿文を作る | `bullet_points` |
| UC-7 | 書いた下書きを、直した箇所つきで校正する | `draft_message`、`proofread_level` |
| UC-8 | 気に入らない案を、追加の指示で作り直す。過去の案を参考にする | `regenerations`、`reference_messages` |
| UC-9 | 文体と長さを調整する | `style_preset_id`、`style_parameters`、`max_length` |
| UC-10 | Tag で、Project やイベントを探す | `GET /v1/projects?tag=`、`GET /v1/events?tag=` |
| UC-11 | これまでに出した案を読み返す | `GET /v1/projects/{project_id}/candidates` |
| UC-12 | 利用者を退会させ、データをまとめて消す | `DELETE /v1/owners/{owner_id}` |
## 3. 判断した点
- 生成に必要なのは、Project と指示文だけにした。旧版の、イベント情報、固定ハッシュタグ、URL の扱い、仮決めの日時などの入力項目は廃止した（指定すると 400）。同じ内容は、Info や説明文に登録して使う。
- 背景資料は 12,000 文字までにした。超えるときは、Document を 4,000 文字まで切り詰め、それでも入らないものは省く。切り詰めたときは、警告 `context_truncated` と、応答の `context` で分かる。
- 背景資料の優先順は、Event の Info、Project の Info、Event の Document、Project の Document の順にした。
- 日時のように ISO 8601 の値が Info にあると、曜日の注記を付けて背景資料に入れる。
- `Idempotency-Key` は任意にした（ヘッダ）。付けた依頼だけ、同じキーの再送で二重に作らない。Project、Event、Document の作成には使えない。
- 整合性の確認（日付、曜日、時刻の不一致は作り直し、URL の不一致は警告）は残した。記載漏れの警告は廃止した。
- Event を消しても、その Event を指定した生成の履歴は残る。Project を消すと、配下も見えなくなる。
- `owner_id` はすべての `/v1` の操作でクエリに付ける。データは Owner ごとに分かれる。
## 4. 既知の限界
- 日付・時刻の抽出は、正規表現による。`19:00:00-21:00` のように、時間帯と UTC オフセットの区別が付かない表記は、オフセットを除く規則を優先する場合がある。
- `GET /v1/events` の並びは、Project をまたぐと、厳密な作成の新しい順にならない。
- 件数の上限がある（Tag は 1 つにつき 20 個、Info は 100 件、Document は 20 件）。Info と Document の上限を超えると 422（`resource_limit_exceeded`）、Tag の上限を超えると 400（`invalid_request`）になる。
- Info の key に使える文字は、文字（漢字、かな、英字など。全角を含む）、数字、`_`、半角の空白、半角の記号 `- . ~ ( ) ' ! * : @ , ; = + & $ < > [ ] { } | ^` に限る。key はパスにも入るので、API Gateway と Powertools のルートに一致する文字だけにした。全角の記号（`・`、`（`、`）`、`、`、`〜`、`！` など）、全角の空白、`/`、`%`、`#`、`?` は使えず、400（`invalid_request`）になる。「参加費（税込）」は「参加費(税込)」のように半角の記号で書く。
- 重複を避けるため、同じ Project と Event の直近 50 件の案の本文を、生成のユーザーメッセージに「すでに出した案（同じ文面を出さない）」として入れる。この部分は背景資料の 12,000 文字の予算に数えない。Instagram のように長い案が多い Project では、モデルへの入力が背景資料の予算の数倍になり、応答時間が延びることがある。
