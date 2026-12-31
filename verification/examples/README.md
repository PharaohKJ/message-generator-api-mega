# examples: Message_API の使い方（Rails_Job 向けの単純な例）

ユーザーストーリーごとに 1 ファイル。上から下へ「リクエストを作る→送る→結果を見る」だけを読める。標準ライブラリだけで、各ファイルは単独で動く。

起動: `verification/local/start_local.sh --no-sam`（Docker 不要）。接続先、トークン、Owner は環境変数 `MESSAGE_API_BASE_URL`（既定 `http://127.0.0.1:3000`）、`MESSAGE_API_TOKEN`（既定 `local-token-main`）、`MESSAGE_API_OWNER_ID`（既定 `example-user-1`）。Owner は、すべての `/v1` の操作にクエリ `owner_id` で付ける。`07_delete.rb` は最後に Owner を丸ごと削除するので、`MESSAGE_API_OWNER_ID` を使わず、実行のたびに専用の一時的な Owner（`example-delete-<乱数>`）を作る。

| ファイル | ストーリー |
|---|---|
| `01_create_project.rb` | プロジェクトを作り、情報（key と value）、説明文、検索用の Tag を登録して、Tag で探す |
| `02_events.rb` | プロジェクトにイベントを作り、イベントの情報と説明文を登録して、Tag で探す |
| `03_generate.rb` | 指示文だけで、プロジェクトとイベントの情報を使って投稿文を 3 案つくる |
| `04_from_bullets_and_proofread.rb` | 箇条書きから投稿文をつくる。下書きを校正して、直した箇所を見る |
| `05_regenerate.rb` | 「もう少しカジュアルに」と指示して作り直す |
| `06_history_and_retry.rb` | これまでに出した案（生成履歴）を一覧する。同じ `Idempotency-Key` で再送する（503 のときは最大 3 回） |
| `07_delete.rb` | イベント、プロジェクト、利用者（Owner）を削除する（一時的な Owner で行い、既存の Owner は消さない） |

生成に必要なのは、プロジェクトと、呼び出し側が書く指示文（`instruction`）だけ。プロジェクトやイベントに登録した情報と説明文があれば、背景資料として自動で使われる。

実行例（`ruby verification/examples/03_generate.rb`）。文面は Mock_Model のものなので、実際の生成モデルでは変わる。先頭の `[ctx ...]` は、Mock_Model が付ける背景資料の件数のしるし。

```
状態: succeeded（Job: job_01MB5B0QGVQ63SGSV8KCT200Y4）
--- 案1（77 文字）
[ctx p=2 e=0 pd=1 ed=0 t=0]前夜祭のお知らせです（案1）。 #タグ1 #タグ2 #タグ3
背景資料: 81/12000 文字、入れた件数 {"event_info" => 0, "project_info" => 2, "event_document" => 0, "project_document" => 1}、切り詰め false
```

`04_from_bullets_and_proofread.rb` の出力（校正の部分）:

```
下書き: 春の音楽祭　　を開催します
校正後: 春の音楽祭　を開催します
  直した箇所: 「　　」→「　」（notation: 連続する全角スペースを 1 つにしました）
```

`06_history_and_retry.rb` の出力:

```
ページ 1: MYX65M, E1NQ3N, RS38W2, VWXEA7
ページ 2: 6YGVVK, EVK659
1回目 Job: job_01MB5B0T0C8FJ890C6VFA22KZ3 / 2回目 Job: job_01MB5B0T0C8FJ890C6VFA22KZ3（同じなら二重生成なし）
1 回目: 503 model_unavailable retryable=true
2 回目: 503 model_unavailable retryable=true
3 回目: 503 model_unavailable retryable=true
```
