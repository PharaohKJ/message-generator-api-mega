# examples: Message_API の使い方（Rails_Job 向けの単純な例）

ユーザーストーリーごとに 1 ファイル。上から下へ「リクエストを作る→送る→結果を見る」だけを読める。標準ライブラリだけで、各ファイルは単独で動く。

起動: `verification/local/start_local.sh --no-sam`（Docker 不要）。接続先とトークンは環境変数 `MESSAGE_API_BASE_URL`（既定 `http://127.0.0.1:3000`）と `MESSAGE_API_TOKEN`（既定 `local-token-main`）。

| ファイル | ストーリー |
|---|---|
| `01_generate.rb` | 新商品のお知らせの文面を 3 案つくって表示する |
| `02_from_bullets.rb` | 箇条書きから投稿文をつくる |
| `03_proofread.rb` | 下書きを校正して、直した箇所を見る |
| `04_regenerate.rb` | 「もう少しカジュアルに」と指示して作り直す |
| `05_history.rb` | これまでに出した案を一覧する |
| `06_retry.rb` | 同じ Idempotency_Key で再送する（503 のときは最大 3 回） |
| `07_delete_owner.rb` | 利用者を削除したとき、その人のデータを消す |

実行例（`ruby verification/examples/01_generate.rb`）。文面は Mock_Model のものなので、実際の生成モデルでは変わる。

```
状態: succeeded（Job: job_01M9JDXX0H10S7HXFM3YW151KA）
--- 案1（70 文字）
新商品「春のブレンド」発売のお知らせです（案1）。 #タグ1 #タグ2 #タグ3
```

`03_proofread.rb` の出力:

```
下書き: 春の音楽祭　　を開催します
校正後: 春の音楽祭　を開催します
  直した箇所: 「　　」→「　」（notation: 連続する全角スペースを 1 つにしました）
```

`06_retry.rb` の出力:

```
1回目 Job: job_01M9... / 2回目 Job: job_01M9...（同じなら二重生成なし）
1 回目: 503 model_unavailable retryable=true
2 回目: 503 model_unavailable retryable=true
3 回目: 503 model_unavailable retryable=true
```
