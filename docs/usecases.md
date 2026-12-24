# 告知の運用ユースケースと、対応する API の指定

広報アカウントの運用で出た要望（API を使うアプリ tewaketter の `docs/mega_api_requirements.md`、REQ-01〜REQ-09）に対する、Message_API の対応をまとめる。仕様は要件 27（`.kiro/specs/message-generator-api/requirements.md`）、使い方は [TUTORIAL.html](../TUTORIAL.html) の第 12 章。

追加した項目はすべて任意で、OpenAPI v1 の中の項目の追加だけで済んでいる。省略したときの動きは、これまでと同じ。

## 1. ユーザーのユースケース

利用者は、1 つのシリーズ（プロジェクト）の下で複数のイベントを持つ、広報アカウントの運用者。

| # | ユースケース | 使う指定 |
|---|---|---|
| UC-1 | 同じイベントについて、投稿ごとに目的を変えて告知を作る（参加募集の開始、登壇者の募集、締切前日のリマインド、当日の会場案内） | `content_instruction` |
| UC-2 | 公式のハッシュタグ（プロジェクト共通とイベント固有）だけを使い、AI に余計なハッシュタグを作らせない。固定のハッシュタグを含めても 280 文字に収める | `fixed_hashtags`、`allow_additional_hashtags`、`reserved_length` |
| UC-3 | 下書きを校正するとき、公式のハッシュタグを消さない | proofread の `fixed_hashtags`（指定がなければ、既存のハッシュタグを保つ） |
| UC-4 | 生成された本文の曜日の誤り（例: 土曜日を「火」と書く）を、利用者が直さなくてよい | 自動（曜日をプロンプトに添え、日時の不一致は作り直す） |
| UC-5 | URL を本文に載せる運用と、返信に貼る運用の両方で、警告が運用と合う | `include_event_url` |
| UC-6 | 公式サイト、申込ページ、タイムテーブルなど複数の URL から、適切なものを本文に載せ、整合性の警告も正しく出す | `event_info.related_urls`（`primary`） |
| UC-7 | 警告を見て、本文のどの記述が、どの設定値と食い違うか、すぐ分かる | 自動（`event_fields`、具体値入りの `message`） |
| UC-8 | 企画段階で日時が仮決めのイベントを、断定せずに告知する | `event_info.schedule_tentative` |
| UC-9 | 箇条書きから作った案で、言い換えられた要点を「未反映」と誤解しない | 自動（`bullet_reflections`） |
| UC-10 | プロジェクト全体の背景と、個別イベントの詳細を分けて渡す | `project_context` |

## 2. 要望と対応

| ID | 要望 | 対応 | 状態 |
|---|---|---|---|
| REQ-01 | 今回の投稿の目的を渡す専用項目 | `content_instruction`（generate、from_bullets） | 対応済み |
| REQ-02 | 固定ハッシュタグ、AI の創作の抑止、固定タグ込みの文字数の保証 | `fixed_hashtags`、`allow_additional_hashtags`、`reserved_length`。proofread は既存のハッシュタグを保つ | 対応済み |
| REQ-03 | 曜日の明示と、日時の不一致の再生成 | プロンプトに曜日を添える。日付・曜日・時刻の不一致は既存のやり直しのラウンドで再生成 | 対応済み |
| REQ-04 | URL の記載方針と、警告の整合 | `include_event_url`（`required`、`optional`、`omit`） | 対応済み |
| REQ-05 | 複数の関連 URL | `event_info.related_urls`（`label`、`url`、`primary`） | 対応済み |
| REQ-06 | 警告の項目名の統一と、人が読めるメッセージ | `event_field` を入力項目名にそろえ、`event_fields` を追加。`message` に具体値 | 対応済み |
| REQ-07 | 仮決めの日時 | `event_info.schedule_tentative` | 対応済み |
| REQ-08 | 要点の反映判定の改善 | モデルが答えた番号と、表記ゆれを除いた一致 | 対応済み |
| REQ-09 | プロジェクト情報とイベント情報の分離 | `project_context` | 対応済み |

## 3. 判断した点

要望書が決めていなかった点と、その判断。

- `include_event_url` の既定は `required`。生成の指示と整合性チェックの方針が噛み合っていなかったので、既定でも URL を本文に書くよう指示する。書かない運用は `optional` か `omit` を指定する。
- `fixed_hashtags` と `allow_additional_hashtags` が省略されたときは、従来どおり `hashtag_count` で決める。固定ハッシュタグを指定したときだけ、固定以外を除く。
- `reserved_length` は、プロンプトの上限と後処理の検査の両方に効く。校正にも効く。
- `related_urls` に `primary` がある場合は、その URL だけを必須にする（`url` は必須にしない）。
- `content_instruction` は proofread では指定できない（`invalid_request`）。指示を無視して成功にすると、利用者が効いていると誤解するため。
- `project_context.hashtags` は本文に自動では入れない。入れるには `fixed_hashtags` を指定する。
- 日時の不一致の再生成は、URL の不一致には行わない。追加のモデル呼び出しは、従来の上限（2 回）の中に収める。
- 要望のうち、モデルへの追加の呼び出しが要る「意味ベースの反映判定」は、生成と同じ呼び出しで、モデルに番号を答えさせる方法にした。

## 4. 既知の限界

- 日付・時刻の抽出は、正規表現による。`19:00:00-21:00` のように、時間帯と UTC オフセットの区別が付かない表記は、オフセットを除く規則を優先する場合がある。
- 校正で `fixed_hashtags` を残すのは、プロンプトでの指示による。校正後の本文に固定ハッシュタグがあるかは、API では検査しない。
- `project_context.related_urls` と `content_instruction` の URL は、本文から取り出し直して照合の候補にする。日本語に挟まれた URL は、途中で分かれて取り出されることがある。
