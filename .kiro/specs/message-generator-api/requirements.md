# Requirements Document

## Introduction

本書は、イベントに関するメッセージを生成・校正する API サーバ（Message_API）の要件を定める。Message_API はいずれ多くの種類のメッセージを扱えるようにするが、初版では SNS 投稿文だけを扱う。Message_API は HTTP の API だけを提供し、画面を持たない。End_User が操作する画面は Ruby on Rails で作られた Rails_App が持ち、Message_API は Rails_App のバックグラウンドジョブ（Rails_Job）から、End_User の操作とは非同期に呼び出される。Message_API は AWS 上に構築する。

要件は、Rails_App 上での End_User の操作の流れから洗い出した。次の表は、操作の段階ごとに、Rails_App 側の処理と、使う Message_API の機能を対応させたものである。

### ユーザー体験の流れと必要な API 機能

| 段階 | End_User の操作 | Rails_App 側の処理 | 使う Message_API の機能 | 関連する要件 |
|---|---|---|---|---|
| 1 | イベント情報を入力する | Rails_App がイベント情報を保存する | なし。Event_Info は生成を依頼するときに送る | 3 |
| 2 | 下書きの本文、または伝えたい要点の箇条書きを書く。どちらも書かずに次へ進んでもよい | Rails_App が下書きまたは箇条書きを保存する | なし | 4、5 |
| 3 | 投稿先の SNS、スタイル、参考にする過去の投稿文、候補数を選ぶ | Rails_App のサーバ側が選択肢を取得して表示する | Platform の一覧、Style_Preset の一覧、Message_History の検索 | 6〜9 |
| 4 | 「生成」または「校正」を押す | Rails_App が Rails_Job を投入し、画面に処理中と表示する | なし | なし |
| 5 | 結果を待つ | Rails_Job が Message_API に生成または校正を依頼し、結果を保存して End_User に表示する | Generation_Job の作成（generate、from_bullets、proofread）、Generation_Job の取得 | 2〜5、9、11、12、16 |
| 6 | 候補を見比べる。気に入らなければ追加の指示を付けて作り直させる | Rails_Job が再生成を依頼する | 再生成 | 10、11 |
| 7 | 候補を、必要なら手直ししてから採用する。または不採用にする | Rails_App が採用・不採用と手直し後の本文を保存する | なし | なし |
| 8 | これまでに作ってもらった文面を見返す | Rails_App のサーバ側が一覧を取得し、Rails_App 側の採用・不採用の記録と合わせて表示する | Message_History の検索、Candidate の取得 | 8 |
| 随時 | 退会などで End_User のデータを消す | Rails_App が削除を依頼する | Owner_ID 単位のデータ削除 | 21 |
| 将来版 | 特に良かった文面に印を付ける | Rails_App が Message_API に Positive_Rating を送る | Positive_Rating の記録 | 25 |

生成・校正・再生成は時間がかかるので Rails_Job から呼び出す。一覧の取得と Candidate の取得はすぐに返るので、Rails_App の画面の処理から呼び出してよい。

### Rails_App と Message_API の役割分担

採用・不採用の判定と、End_User が手直しした後の本文は、Rails_App が管理する。Message_API は、提示したすべての Candidate を採用・不採用にかかわらず保存し、一覧と 1 件の取得で返す。保存した Candidate は、次の生成でこれまでの案と同じ文面を出さないために、生成モデルへの指示にも使う（要件 11）。

| 区分 | Rails_App が行うこと | Message_API が行うこと |
|---|---|---|
| 画面と入力 | 画面の表示。イベント情報、下書き、箇条書きの入力と保存 | なし |
| 依頼 | Rails_Job の投入。Idempotency_Key と Correlation_ID の採番。retryable に従った再試行 | 認証と権限の確認、入力の検証、再送の判定、呼び出し量の制限 |
| 生成と校正 | なし | 生成、校正、再生成。Platform の制約の適用、日時と URL の照合、Content_Policy による検査、これまでの案との重複の回避 |
| 結果 | 結果の保存と表示。校正の変更を 1 件ずつ受け入れるか戻すかの処理 | Candidate の保存。これまでに提示した文章の一覧と 1 件の取得 |
| 採用 | 採用・不採用と、手直し後の本文の管理 | なし。将来版で Positive_Rating だけを受け付ける（要件 25） |
| データの削除 | 退会時に削除を依頼する | Owner_ID 単位のデータ削除 |

### API リソースの一覧

Message_API が扱うエンティティと、REST API のエンドポイントの対応は次のとおり。パスは要件化のための案で、design フェーズで OpenAPI 3 の定義として確定させる。

| エンティティ | エンドポイント | 操作 | 版 | 関連する要件 |
|---|---|---|---|---|
| ヘルスチェック | `GET /health` | 稼働の確認 | 初版 | 23 |
| Platform | `GET /v1/platforms` | Platform の一覧の取得 | 初版 | 7 |
| Style_Preset | `GET /v1/style-presets` | Style_Preset の一覧の取得 | 初版 | 6 |
| Generation_Job | `POST /v1/generation-jobs` | 生成と校正の依頼（generate、from_bullets、proofread） | 初版 | 2〜7、9、11〜17 |
| Generation_Job | `GET /v1/generation-jobs/{job_id}` | Generation_Job の取得 | 初版 | 2、17 |
| Generation_Job | `POST /v1/generation-jobs/{job_id}/regenerations` | 再生成の依頼（新しい Generation_Job を作る） | 初版 | 10、11 |
| Candidate | `GET /v1/candidates?owner_id={owner_id}` | Message_History の検索（これまでに提示した文章の一覧） | 初版 | 8 |
| Candidate | `GET /v1/candidates/{candidate_id}` | Candidate の取得 | 初版 | 8 |
| Owner | `DELETE /v1/owners/{owner_id}` | Owner_ID 単位のデータ削除 | 初版 | 21 |
| Generation_Job の結果 | Rails_App 側の Callback_URL への `POST` | Callback_Delivery | 次版 | 18 |
| Generation_Job の結果 | Completion_Event の購読 | PubSub_Delivery | 将来版 | 19 |
| Positive_Rating | `PUT` と `DELETE` の `/v1/candidates/{candidate_id}/positive-rating` | Positive_Rating の記録と取り消し | 将来版 | 25 |

API_Client、Idempotency_Key の記録、Message_Type と Platform_Profile の設定データは、Message_API の内部と運用者が扱うもので、公開する REST API のエンドポイントは持たない。

### Rails_App なしで試す

Rails_App を用意しなくても Message_API を試せるように、Verification_Toolkit を Message_API と同じリポジトリで配る（要件 26）。これは、生成モデルを呼ぶ処理の検証が難しかった反省から、初版の範囲に含める。

- **Ruby の Sample_Client**: Message_API を呼び出す短いスクリプト。開発者が Rails_App なしで動作を確かめるために使い、Rails_App 側の呼び出し方（Idempotency_Key と Correlation_ID の採番、認証、retryable に応じた再試行）の手本も兼ねる。
- **Mock_Model での起動**: 生成モデル（Bedrock）と Content_Policy（Guardrails）を、あらかじめ決めた結果を返す偽の実装に差し替えて起動する。外部のネットワーク接続と AWS の認証情報なしで、決まった結果で動かせる。
- **Test_Scenario**: 各操作について、正常・入力の検証失敗・冪等な再送・認証失敗を確かめるケース。機械で実行して合否を判定でき、継続的インテグレーションでも動かせる。

### 図

PlantUML の原稿と描画した SVG を `diagrams/` に置いた。

- ユースケース図: [diagrams/usecase.puml](diagrams/usecase.puml)（[SVG](diagrams/usecase.svg)）
- エンティティと REST リソース: [diagrams/resources.puml](diagrams/resources.puml)（[SVG](diagrams/resources.svg)）
- シーケンス 1、イベント情報から投稿文を作ってもらい、採用する: [diagrams/seq-01-generate.puml](diagrams/seq-01-generate.puml)（[SVG](diagrams/seq-01-generate.svg)）
- シーケンス 2、下書きを校正してもらう: [diagrams/seq-02-proofread.puml](diagrams/seq-02-proofread.puml)（[SVG](diagrams/seq-02-proofread.svg)）
- シーケンス 3、これまでに提示した文章を見返し、参考にする文を選ぶ: [diagrams/seq-03-history.puml](diagrams/seq-03-history.puml)（[SVG](diagrams/seq-03-history.svg)）
- シーケンス 4、Rails_Job の再試行: [diagrams/seq-04-retry.puml](diagrams/seq-04-retry.puml)（[SVG](diagrams/seq-04-retry.svg)）

### 結果の返し方を段階的に増やす

Message_API は、結果の返し方を次の順に増やす。

1. 初版: 同期レスポンス。Rails_Job は、生成を依頼した HTTP リクエストの応答で結果を受け取る。
2. 次版: Message_API が依頼をキューに入れてすぐに応答し、処理の完了後に Rails_App 側の URL へ HTTP POST で結果を送る（コールバック）。
3. 将来版: Message_API が処理の完了時に完了イベントを発行し、Rails_App 側のバックグラウンドジョブが購読して結果を受け取る（Pub/Sub）。

初版の API には、Job_ID、Idempotency_Key、Delivery_Mode、共通の Result_Envelope を最初から持たせる。これにより、次版以降で返し方を追加しても、依頼の形と結果の形は変わらず、Rails_Job 側の変更は返し方の切り替えで済む（要件 2、15、17）。

### 初版の範囲

初版に含むものは次のとおり。

- SNS 投稿文（Message_Type が sns_post）の生成、箇条書きからの生成、校正、追加指示による再生成
- Style_Preset と Style_Parameters によるスタイルの指定
- これまでに提示した文章（Message_History）の一覧と 1 件の取得、参考としての指定
- これまでに提示した案と同じ文面を出さないための重複の回避
- 同期レスポンスによる結果の返却
- 次版・将来版の返し方に備えた API 契約（Delivery_Mode の項目、共通の Result_Envelope）
- Rails_App なしで Message_API を試すための Verification_Toolkit（Ruby の Sample_Client、テストケース、Mock_Model での起動手段）

初版に含まないものは次のとおり。

- 画面
- 採用・不採用と、手直し後の本文の管理（Rails_App が行う）
- Positive_Rating の受け付けと、それを使った Reference_Message の自動選択（要件 25 は将来版の要件として先に定めておく）
- SNS への投稿そのもの
- 画像や動画の生成
- End_User の認証（Rails_App が行う）
- End_User 独自の Style_Preset の登録
- Callback_Delivery と PubSub_Delivery の実装（要件 18、19 は次版以降の要件として先に定めておく）
- **Content_Policy による入力・出力の検査の実装（要件 13、Bedrock Guardrails）**。初版では検査を行わず（素通り）、API 契約（エラーコード content_policy_violation など）だけ用意して、後から検査を足せるようにする。要件 13 は、あとで有効にする要件として先に定めておく。
- **運用者への通知（要件 23 の受け入れ基準 5、CloudWatch Alarms と SNS）**。初版では構造化ログとメトリクスの記録（要件 23 の受け入れ基準 1〜4）までとし、しきい値による通知はあとで足す。

本書に出てくる数値（候補数や文字数の上限、タイムアウト、保持期間、再送の回数など）は、検討のための初期値の案である。【要確認】の付いた項目とあわせて、design フェーズで確定させる。

### 今後の検討事項（記録。初版では作らない）

初版の実装の判断材料として、次の要望を記録しておく。初版では作らず、後で要件に起こす。

- **Rails 側のプロジェクト単位のレートリミット**: 初版の流量制限は API_Client 単位（要件 22）である。Rails 側のプロジェクトごとに 1 秒あたりの流量を分けられると運用しやすい、という要望がある。実現の道は 2 つ考えられる。(a) プロジェクトごとに API_Client を分け、認証情報と流量の上限を別にする。(b) 1 つの API_Client のまま、リクエスト中のプロジェクト識別子に応じて、認証の段で流量の区分を分ける。どちらも「プロジェクト」を Owner_ID と同じにするか別の項目にするかを決める必要がある。
- **生成モデルのスループットの拡張と大阪リージョンの利用**: 初版は生成モデルを東京リージョンのオンデマンド推論だけで使い、スケールの手当てをしない。オンデマンドのクォータを超えた呼び出しは、要件 14 の受け入れ基準 5 により 503（retryable=true）として扱い、API_Client の再試行に委ねる。より高いスループットや、リージョンをまたぐ振り分けが要るようになったら、オンデマンドのクォータ引き上げ、Provisioned Throughput、日本国内クロスリージョン推論（東京と大阪にまたがる）を検討する。大阪リージョンの呼び出しは、このとき改めて設計する。データは日本国内に保つ前提は変えない。

## Glossary

- **Message_API**: 本書で要件を定める、メッセージを生成・校正する API サーバ。HTTP の API だけを提供し、画面を持たない。
- **Rails_App**: End_User が操作する、Ruby on Rails で作られた Web アプリケーション。メッセージ作成のための画面はすべて Rails_App が持つ。Candidate の採用・不採用の判定と、End_User が手直しした後の本文も Rails_App が管理する。
- **Rails_Job**: Rails_App のバックグラウンドジョブ。End_User の操作とは非同期に動き、Message_API に生成・校正・再生成を依頼する。
- **End_User**: Rails_App を操作してメッセージを作る人。End_User は Message_API を直接呼び出さない。
- **API_Client**: Message_API を呼び出すサーバ側のプログラム。運用者が Message_API に登録し、認証情報を発行する。初版の API_Client は Rails_App のサーバ側の処理で、生成・校正・再生成は Rails_Job から呼び出す。
- **運用者**: Message_API を AWS 上で運用し、API_Client の登録や設定を行う担当者。
- **Owner_ID**: Rails_App の中でメッセージの持ち主（利用者または組織）を表す ID。API_Client がリクエストで指定し、Message_API は API_Client の指定をそのまま信頼する。
- **Event_Info**: イベントに関する情報。Event_Ref、イベント名、開始日時、終了日時、開催場所、概要、URL、対象者、主催者、追加項目（キーと値の組）からなる。
- **Event_Ref**: Rails_App 側でイベントを識別する ID。API_Client が Event_Info に含めて送る。
- **Bullet_Points**: End_User が書いた、メッセージに盛り込みたい要点の箇条書き。
- **Draft_Message**: End_User が書いた、校正の対象になる投稿文の下書き。
- **Message_Type**: メッセージの種類。初版では SNS 投稿文を表す sns_post だけを提供する。
- **Platform**: 投稿先の SNS。
- **Platform_Profile**: Platform ごとの制約の定義。文字数の上限、文字数の数え方、ハッシュタグの数の上限、URL の文字数の数え方を持つ。
- **Generation_Mode**: 依頼する処理の種類。Event_Info から生成する generate、Bullet_Points から生成する from_bullets、Draft_Message を校正する proofread の 3 種類がある。
- **Generation_Job**: 生成・校正・再生成の 1 回の依頼を表す処理の単位。入力、状態、結果、使用した生成モデルの識別子、生成の指示に使ったテンプレートの版を持つ。再生成で作成した Generation_Job は、元の Job_ID を親 Job_ID として持つ。Delivery_Mode が callback または pubsub の Generation_Job は、結果を通知できたかどうかを示す通知状態（通知できなかった場合は delivery_failed）も持つ。
- **Job_ID**: Generation_Job を一意に識別する ID。
- **Candidate**: Generation_Job の結果として返す投稿文の案 1 件。Candidate_ID、本文、ハッシュタグの一覧、文字数、警告を持つ。Generation_Mode が from_bullets のときは Bullet_Points の項目ごとの反映状況を、proofread のときは変更一覧を、あわせて持つ。Candidate は採用・不採用の状態を持たない。
- **Candidate_ID**: Candidate を Message_API 全体で一意に識別する ID。
- **Style_Preset**: あらかじめ定義した Style_Parameters の組み合わせ。ID、表示名、説明、Style_Parameters の値を持つ。Style_Preset のうち 1 つを既定の Style_Preset とする。
- **Style_Parameters**: 文章のスタイルを決める項目の集まり。トーン、文体、長さ、絵文字の量、ハッシュタグの数、出力言語からなる。
- **Proofread_Level**: 校正でどこまで直すかの指定。誤字脱字・文法・表記ゆれだけを直す minimal、文体の統一と文字数の調整も行う standard、文の組み立てから書き直す rewrite の 3 段階がある。
- **Reference_Message**: 生成・校正で、文体や構成の手本として使う過去の投稿文。API_Client は Message_History の Candidate_ID を指定するか、本文を直接指定する。End_User が手直しした後の本文は、本文の直接指定で渡す。将来版では、Positive_Rating が記録された Candidate からの自動選択も指定できる。
- **Message_History**: Message_API が保存した、これまでに API_Client に返した Candidate の集まり。Rails_App は「これまでに提示した文章の一覧」として取り出し、Message_API は次の生成でこれまでの案と同じ文面を出さないために使う。
- **Positive_Rating**: ある Candidate が良かったことを示す、API_Client から Message_API への連絡。将来版で受け付ける。
- **Consistency_Warning**: Candidate または Draft_Message の日付・時刻・URL が Event_Info と食い違う、または Event_Info の値の記載がないことを示す警告。種別として不一致と記載漏れがある。
- **Content_Policy**: 運用者が定める、入力と出力で許容しない内容の基準。
- **Delivery_Mode**: 結果の返し方の指定。同期レスポンスで返す sync、HTTP POST で送る callback、完了イベントを発行する pubsub がある。省略した場合は sync として扱う。初版は sync だけに対応する。
- **Callback_Delivery**: Delivery_Mode が callback のときの結果の返し方。次版で有効にする。
- **PubSub_Delivery**: Delivery_Mode が pubsub のときの結果の返し方。将来版で有効にする。
- **Callback_URL**: Callback_Delivery での結果の送信先 URL。API_Client がリクエストで指定する。
- **Completion_Event**: PubSub_Delivery で、Generation_Job の完了時に Message_API が発行するイベント。
- **Result_Envelope**: Generation_Job の結果を表す共通の形式。Job_ID、親 Job_ID（再生成で作成した Generation_Job の場合）、状態、Message_Type、Generation_Mode、Platform、適用した Style_Parameters、適用した Proofread_Level（Generation_Mode が proofread の場合）、使った Reference_Message、Candidate の一覧、警告、エラー（エラーコード、説明文、retryable）、Correlation_ID、作成日時、更新日時を持つ。
- **Idempotency_Key**: 同じ依頼の再送を見分けるために API_Client がリクエストに付ける一意の文字列。
- **Correlation_ID**: API_Client が処理を追跡するためにリクエストに付ける ID。Rails_App 側のジョブ ID などを入れる。
- **Sync_Timeout**: Delivery_Mode が sync のときに、Message_API が処理の完了を待つ上限の時間。
- **Verification_Toolkit**: Rails_App を用意せずに Message_API を動かして確かめるための一式。Sample_Client、テストケース（Test_Scenario の集まり）、Mock_Model を使った起動手段からなる。Message_API と同じリポジトリで配る。
- **Sample_Client**: Ruby で書いた、Message_API を呼び出す短いスクリプト。開発者が Rails_App なしで動作を確かめるために使い、Rails_App 側の実装の手本も兼ねる。
- **Test_Scenario**: 1 つの操作の入力と、期待する応答（HTTP ステータス、Result_Envelope の主な項目、エラーコード）を組にした確認用のケース。Verification_Toolkit から機械で実行できる。
- **Mock_Model**: 生成モデル（Bedrock）と Content_Policy（Guardrails）の代わりに、あらかじめ決めた結果を返す偽の実装。Message_API を、外部の生成モデルを呼ばずに、決まった結果で動かすために使う。

## Requirements

### Requirement 1: API_Client の認証と認可

**User Story:** 運用者として、Rails_App 以外からの利用と、ほかの API_Client のデータの閲覧を防ぐために、登録した API_Client だけが Message_API を呼び出せるようにしたい。

#### Acceptance Criteria

1. WHEN Message_API がヘルスチェック以外の API 呼び出しを受信したとき、THE Message_API SHALL 入力の検証より先に、API_Client の認証情報の検証と、呼び出された操作が許可されているかの判定を、この順に行う。
2. IF リクエストに認証情報が含まれていない場合、または認証情報が Message_API に登録されていない、もしくは失効している場合、THEN THE Message_API SHALL 呼び出された操作を実行せず、Generation_Job の作成を含めて保存データを変更せずに、HTTP ステータス 401 と retryable=false を返す。
3. THE Message_API SHALL 運用者が API_Client ごとに、Platform の一覧の取得、Style_Preset の一覧の取得、Message_History の検索、Candidate の取得、生成と校正の依頼、再生成の依頼、Generation_Job の取得、Owner_ID 単位のデータ削除のそれぞれについて、呼び出しを許可するかどうかを設定できるようにする。
4. IF 認証に成功した API_Client が、運用者が許可していない操作を呼び出した場合、THEN THE Message_API SHALL 呼び出された操作を実行せず、Generation_Job の作成を含めて保存データを変更せずに、HTTP ステータス 403 と retryable=false を返す。
5. THE Message_API SHALL Generation_Job と Candidate を、依頼した API_Client とリクエストで指定された Owner_ID の組に結び付けて保存する。
6. WHEN API_Client が Generation_Job の取得、Message_History の検索、Candidate の取得、Reference_Message の指定、再生成を要求したとき、THE Message_API SHALL 呼び出し元の API_Client に属するデータだけを、応答と、生成の入力（要件 11 の比較対象の Candidate を含む）に使い、ほかの API_Client のデータは、Owner_ID が同じ値でも使わない。
7. THE Message_API SHALL TLS 1.2 以上の HTTPS による接続だけを受け付け、平文の HTTP または TLS 1.2 未満の接続で届いたリクエストを処理しない。
8. WHEN 運用者が API_Client の認証情報を再発行したとき、THE Message_API SHALL 新しい認証情報を発行し、古い認証情報を、運用者が失効の操作を行うまで有効なまま扱う。
9. WHEN 運用者が認証情報を失効させたとき、または API_Client の権限を変更したとき、THE Message_API SHALL 操作から 60 秒を過ぎた後に受信したリクエストを、失効または変更を反映した状態で認証し、権限を判定する。
10. WHEN 運用者が API_Client を新しく登録したとき、THE Message_API SHALL 運用者が操作ごとに許可するまで、その API_Client にどの操作の呼び出しも許可しない。
11. WHEN API_Client が Owner_ID を指定したデータの削除を要求したとき、THE Message_API SHALL 呼び出し元の API_Client に属するデータだけを削除の対象にし、ほかの API_Client のデータは、Owner_ID が同じ値でも削除しない。

### Requirement 2: Generation_Job と Job_ID

**User Story:** Rails_Job の開発者として、結果の取得と再試行を Job_ID で結び付け、Rails_App 側の採用・不採用の記録を Candidate_ID で結び付けるために、生成や校正を 1 回依頼するごとに Job_ID と Candidate_ID を受け取りたい。

#### Acceptance Criteria

1. WHEN 生成、校正、または再生成のリクエストが、認証と権限の確認、入力の検証、Idempotency_Key の確認、呼び出し量の制限のいずれでもエラー応答にならず、既存の Generation_Job を返す再送（要件 15）にも当たらないとき、THE Message_API SHALL そのリクエストについて Generation_Job を 1 件だけ作成し、これまでに発行したどの Job_ID とも異なる Job_ID を発行して、リクエストへの応答に含める。
2. THE Message_API SHALL 生成、校正、再生成の各リクエストで、Owner_ID を、1 文字以上 128 文字以下の文字列からなる必須の項目として受け付ける。
3. THE Message_API SHALL Generation_Job の状態を、queued、processing、succeeded、failed のうち常にいずれか 1 つの値で管理する。
4. THE Message_API SHALL Generation_Job を queued の状態で作成し、状態を queued から processing、queued から failed、processing から succeeded、processing から failed の 4 通りの向きにだけ変える。
5. THE Message_API SHALL 各 Candidate に Message_API 全体で一意の Candidate_ID を付け、同じ Candidate には、Result_Envelope、Message_History の検索結果、Candidate の取得の結果のどれで示すときも同じ Candidate_ID を使う。
6. WHEN API_Client が Job_ID を指定して Generation_Job を取得し、その Job_ID が受け入れ基準 7 の条件に当たらないとき、THE Message_API SHALL Generation_Job の状態にかかわらず、HTTP ステータス 200 と、取得した時点の状態を持つ Result_Envelope を返す。
7. IF 指定された Job_ID の Generation_Job が存在しない（保持期間を過ぎて削除された場合を含む）、呼び出し元の API_Client に属さない、または Owner_ID 単位の削除を受け付けた Owner_ID に属する場合、THEN THE Message_API SHALL どの場合にも同じエラーコードで HTTP ステータス 404 を返す。
8. WHEN API_Client が 1 文字以上 128 文字以下の Correlation_ID を付けて生成、校正、または再生成のリクエストを送信したとき、THE Message_API SHALL Correlation_ID を Generation_Job に記録し、その Generation_Job の Result_Envelope に受け取った値のまま含める。
9. WHEN Message_API が Generation_Job の処理で生成モデルを呼び出したとき、THE Message_API SHALL 呼び出した生成モデルの識別子と、生成の指示に使ったテンプレートの版をその Generation_Job に記録し、後から生成モデルの設定やテンプレートを変えても記録した値を変えない。
10. WHILE Generation_Job の状態が queued または processing である間、WHEN API_Client がその Job_ID を指定して Generation_Job を取得したとき、THE Message_API SHALL 空の Candidate の一覧を持つ Result_Envelope を返す。
11. WHILE Generation_Job の状態が succeeded である間、WHEN API_Client がその Job_ID を指定して Generation_Job を取得したとき、THE Message_API SHALL Generation_Job が succeeded になった時点と同じ件数、同じ順序、同じ内容の Candidate の一覧と、同じ警告を持つ Result_Envelope を返す。
12. WHILE Generation_Job の状態が failed である間、WHEN API_Client がその Job_ID を指定して Generation_Job を取得したとき、THE Message_API SHALL 空の Candidate の一覧と、failed にしたときと同じエラーコードと retryable を持つエラーを含む Result_Envelope を返す。

### Requirement 3: Event_Info からの生成

**User Story:** End_User として、白紙から文章を考える手間を省くために、イベント情報を入れるだけで SNS 投稿文の候補を受け取りたい。

#### Acceptance Criteria

1. WHEN API_Client が Generation_Mode に generate を指定し、Event_Info を含むリクエストを送信したとき、THE Message_API SHALL Event_Info のイベント名を、リクエストで指定された文字列のまま本文に含む Candidate を生成する。【要確認】
2. THE Message_API SHALL Event_Info の項目として、Event_Ref、イベント名、開始日時、終了日時、開催場所、概要、URL（http または https で始まる絶対 URL）、対象者、主催者、追加項目（キーと値の組）を、要件 14 の受け入れ基準 6 に定めた文字数と組の数の範囲で受け付ける。
3. THE Message_API SHALL Generation_Mode が generate のリクエストで、Event_Info と Event_Info のイベント名を必須の項目として扱い、空文字列または空白文字だけのイベント名をイベント名の欠落として扱う。
4. THE Message_API SHALL Event_Info の開始日時と終了日時を、タイムゾーンの指定（Z、または +09:00 のような UTC からの時差）を含む ISO 8601 形式の日時として受け付ける。
5. WHEN API_Client が、Generation_Mode が generate または from_bullets のリクエストで、候補数を 1 以上 5 以下の整数で指定したとき、THE Message_API SHALL 返す Candidate の件数と、要件 7 の受け入れ基準 9、要件 11 の受け入れ基準 5、要件 13 の受け入れ基準 3 で警告として示した件数の合計を、指定された候補数と同じにする。
6. WHEN API_Client が、Generation_Mode が generate または from_bullets のリクエストで、候補数を省略したとき、THE Message_API SHALL 候補数を 3 として扱い、受け入れ基準 5 と同じ規則で Candidate を返す。
7. THE Message_API SHALL 同じ Generation_Job の中の Candidate の本文を、前後の空白文字を除いて比べたときに互いに異なる文字列にする。
8. THE Message_API SHALL 各 Candidate に、本文、本文に含むハッシュタグを本文中の表記のまま本文に現れる順に並べた一覧、対象 Platform の Platform_Profile の数え方による本文の文字数、警告の一覧を含め、ハッシュタグまたは警告がない場合はその一覧を空の一覧にする。
9. IF Event_Info の開始日時または終了日時がタイムゾーンの指定を含まない場合、開始日時または終了日時が ISO 8601 形式の日時として解釈できない場合、終了日時が開始日時より前である場合、または URL が http か https で始まる絶対 URL でない場合、THEN THE Message_API SHALL 入力の検証の失敗として扱い、HTTP ステータス 400 と、問題のある項目の項目名と理由を返す。
10. IF 候補数が 1 以上 5 以下の整数でない場合、THEN THE Message_API SHALL 入力の検証の失敗として扱い、HTTP ステータス 400 と、候補数の項目名と理由を返す。
11. THE Message_API SHALL Candidate の本文に記載する開始日時と終了日時の日付と時刻を、Event_Info で指定されたタイムゾーンで表した値にする。

### Requirement 4: Bullet_Points からの生成

**User Story:** End_User として、自分の意図した内容を落とさずに文章にするために、伝えたい要点を箇条書きで渡して投稿文にしてもらいたい。

#### Acceptance Criteria

1. WHEN API_Client が Generation_Mode に from_bullets を指定し、Bullet_Points と Event_Info を含むリクエストを送信したとき、THE Message_API SHALL Bullet_Points と Event_Info の両方を素材として Candidate を生成する。
2. THE Message_API SHALL Generation_Mode が from_bullets のリクエストで、Bullet_Points を必須の項目とし、1 項目以上 20 項目以下で、各項目が空白文字以外の文字を 1 文字以上含み、Unicode コードポイント単位で 200 文字以下である一覧を受け付ける。
3. WHEN Generation_Mode が from_bullets の Generation_Job（要件 10 の再生成で作成したものを含む）で Candidate を生成したとき、THE Message_API SHALL 各 Candidate に、Bullet_Points の項目と同じ件数、同じ順で反映状況を含め、各反映状況に、先頭を 1 とする項目の番号と、反映または未反映の区分を含める。
4. IF 対象 Platform の文字数上限のために、Bullet_Points の一部の項目を Candidate の本文に含められない場合、THEN THE Message_API SHALL その Candidate の反映状況で、本文に含めなかった項目を未反映として示す。
5. WHEN API_Client が Generation_Mode に from_bullets を指定し、Bullet_Points を含み Event_Info を含まないリクエストを送信したとき、THE Message_API SHALL Event_Info の欠落をエラーとせず、Bullet_Points だけを素材として Candidate を生成する。
6. IF Generation_Mode が from_bullets のリクエストで、Bullet_Points の項目が 0 件または 21 件以上である場合、または空文字列の項目、空白文字だけの項目、200 文字を超える項目を含む場合、THEN THE Message_API SHALL Generation_Job を作成せず、HTTP ステータス 400 と違反の理由を返し、違反が個々の項目にある場合はその項目の番号も返す。
7. THE Message_API SHALL 反映状況では、項目の内容をそのまま、または言い換えや要約によって本文に盛り込んだ項目を反映とし、対象 Platform の文字数上限のために本文に含められなかった項目だけを未反映とする。
8. IF Generation_Mode が from_bullets のリクエストに Event_Info が含まれない場合、THEN THE Message_API SHALL Candidate に Consistency_Warning を付けない。

### Requirement 5: Draft_Message の校正

**User Story:** End_User として、直しを受け入れるかどうかを自分で決めるために、自分で書いた投稿文を校正してもらい、どこをなぜ直したかを確かめたい。

#### Acceptance Criteria

1. WHEN API_Client が Generation_Mode に proofread を指定し、Draft_Message を含むリクエストを送信したとき、THE Message_API SHALL リクエストに Event_Info を含むかどうかと候補数の指定にかかわらず、校正後の本文を持つ Candidate を 1 件だけ返す。
2. THE Message_API SHALL Generation_Mode が proofread のリクエストで、Draft_Message を必須の項目とし、Unicode コードポイント単位で数えて 1 文字以上 5,000 文字以下の本文を受け付ける。
3. THE Message_API SHALL Generation_Mode が proofread の Generation_Job の Candidate に、開始位置の昇順に並べた変更一覧を含め、各変更に、変更前の文字列、変更後の文字列、Draft_Message 内の開始位置と終了位置、変更の種別、1 文字以上 200 文字以下の理由を含める。
4. THE Message_API SHALL 各変更の種別を、誤字脱字、文法、表記ゆれ、文体、文字数調整のうちいずれか 1 つで示す。
5. THE Message_API SHALL 開始位置と終了位置を、API_Client が送信したままの Draft_Message（Unicode 正規化や改行コードの変換をする前の文字列）の先頭の文字を 0 として数えた Unicode コードポイント単位の位置で示し、Draft_Message の開始位置から終了位置の直前までの文字列を変更前の文字列と一致させる。
6. THE Message_API SHALL 変更一覧の変更どうしの範囲を重ねず、Draft_Message の各変更の範囲を変更後の文字列に置き換えた結果を、校正後の本文と一致させる。
7. WHEN API_Client が Generation_Mode に proofread を指定し、Proofread_Level を省略したリクエストを送信したとき、THE Message_API SHALL Proofread_Level に standard を適用する。
8. WHEN API_Client が Generation_Mode に proofread を指定し、Proofread_Level に minimal を指定したリクエストを送信したとき、THE Message_API SHALL 変更一覧のすべての変更の種別を、誤字脱字、文法、表記ゆれのいずれかにする。
9. WHEN Message_API が Draft_Message に直す箇所を 1 件も見つけなかったとき、THE Message_API SHALL Generation_Job を succeeded とし、Draft_Message と 1 文字も違わない本文と、0 件の変更一覧を持つ Candidate を返す。
10. THE Message_API SHALL Generation_Mode が proofread の Generation_Job で、実際に適用した Proofread_Level を Result_Envelope に含める。
11. IF Proofread_Level に minimal、standard、rewrite 以外の値が指定された場合、THEN THE Message_API SHALL HTTP ステータス 400、エラーコード unsupported_value、対応している値の一覧を返す。
12. IF Generation_Mode が proofread のリクエストで Draft_Message が 0 文字である場合、THEN THE Message_API SHALL HTTP ステータス 400 と、項目名 Draft_Message と、文字数が下限に満たないことを示す理由を返す。

### Requirement 6: スタイルの指定

**User Story:** End_User として、イベントの性格や自分のアカウントの語り口に合った文章を得るために、投稿の雰囲気に合うスタイルを選びたい。

#### Acceptance Criteria

1. WHEN API_Client が Style_Preset の一覧を要求したとき、THE Message_API SHALL 提供しているすべての Style_Preset について、ID、表示名、説明、Style_Parameters の 6 項目の値、既定の Style_Preset かどうかを返す。
2. THE Message_API SHALL Style_Parameters として、API 定義に示した選択肢のうち 1 つを値とするトーン、文体、長さ、絵文字の量、出力言語と、0 以上の整数を値とするハッシュタグの数を、それぞれ省略できる項目として受け付ける。
3. WHEN API_Client が Style_Preset の ID を指定し、個別の Style_Parameters を指定しなかったとき、THE Message_API SHALL 指定された Style_Preset の Style_Parameters を適用して Candidate を生成する。
4. WHEN API_Client が Style_Preset の ID と個別の Style_Parameters を両方指定したとき、THE Message_API SHALL 個別に指定された項目には指定された値を、指定されなかった項目には Style_Preset の値を適用する。
5. WHEN API_Client が Style_Preset の ID を省略したとき、THE Message_API SHALL 個別に指定された項目には指定された値を、指定されなかった項目には既定の Style_Preset の値を適用する。
6. THE Message_API SHALL 既定の Style_Preset の出力言語を日本語にする。
7. WHEN API_Client が自由記述のスタイル指示を指定したとき、THE Message_API SHALL 適用する Style_Parameters の値と食い違わない範囲で、スタイル指示を Candidate の生成に反映する。
8. THE Message_API SHALL 自由記述のスタイル指示として 500 文字以下の文字列を受け付ける。
9. IF 指定された Style_Preset の ID が存在しない場合、THEN THE Message_API SHALL HTTP ステータス 400 とエラーコード unknown_style_preset を返す。
10. THE Message_API SHALL Style_Preset、個別に指定された項目、既定の Style_Preset から決めた Style_Parameters の 6 項目すべての値を、適用した Style_Parameters として Result_Envelope に含める。
11. IF Style_Parameters のトーン、文体、長さ、絵文字の量、出力言語のいずれかに API 定義の選択肢にない値が指定された場合、またはハッシュタグの数に負の整数が指定された場合、THEN THE Message_API SHALL HTTP ステータス 400、エラーコード unsupported_value、問題のある項目名、その項目で指定できる値を返す。
12. WHEN Generation_Mode が generate または from_bullets の Generation_Job で Candidate を生成するとき、THE Message_API SHALL 各 Candidate のハッシュタグの数を、適用した Style_Parameters のハッシュタグの数と、対象 Platform のハッシュタグの数の上限の、小さいほう以下にする。
13. WHEN Generation_Mode が proofread の Generation_Job で校正後の本文を作るとき、THE Message_API SHALL Style_Parameters と自由記述のスタイル指示を、Proofread_Level で許される変更の種別の範囲でだけ校正後の本文に反映する。

### Requirement 7: Platform ごとの制約

**User Story:** End_User として、投稿するときに文字数の超過を直す手間を省くために、投稿先の SNS の制約に収まる文章を受け取りたい。

#### Acceptance Criteria

1. WHEN API_Client が Platform の一覧を要求したとき、THE Message_API SHALL 提供しているすべての Platform について、ID、表示名と、Platform_Profile の文字数の上限、文字数の数え方、ハッシュタグの数の上限、URL の文字数の数え方を返す。
2. THE Message_API SHALL 生成と校正の各リクエストで、Platform の一覧で返す Platform の ID のうち 1 つを、対象の Platform を示す必須の項目として受け付ける。
3. THE Message_API SHALL 初版の Platform として X、Instagram、Facebook を提供する。【要確認】
4. THE Message_API SHALL Candidate の文字数を、ハッシュタグと URL を含む本文全体について対象 Platform の Platform_Profile に定めた文字数の数え方で数え、本文中の URL の部分は Platform_Profile に定めた URL の文字数の数え方で数える。
5. WHEN Message_API が、Generation_Mode に generate または from_bullets を指定した Generation_Job（再生成で作成した Generation_Job を含む）の結果を返すとき、THE Message_API SHALL 返すすべての Candidate の文字数を対象 Platform の文字数上限以下にする。
6. WHEN Message_API が、Generation_Mode に proofread を指定し、適用した Proofread_Level が standard または rewrite である Generation_Job の結果を返すとき、THE Message_API SHALL 校正後の本文の文字数を対象 Platform の文字数上限以下にする。
7. IF 適用した Proofread_Level が minimal で、校正後の本文の文字数が対象 Platform の文字数上限を超える場合、THEN THE Message_API SHALL 上限と実際の文字数を示す文字数超過の警告を付けた Candidate を、状態が succeeded の Result_Envelope で返す。
8. WHEN Message_API が、Generation_Mode に generate または from_bullets を指定した Generation_Job、または適用した Proofread_Level が standard か rewrite である proofread の Generation_Job の結果を返すとき、THE Message_API SHALL 各 Candidate の本文に含むハッシュタグの数を、対象 Platform のハッシュタグの数の上限以下にする。
9. IF Generation_Mode に generate または from_bullets を指定した Generation_Job で、生成のやり直しを上限まで行った後も、文字数上限以下の Candidate が 1 件以上あるものの候補数（省略時は 3 件）に満たない場合、THEN THE Message_API SHALL 文字数上限以下の Candidate だけを状態が succeeded の Result_Envelope で返し、文字数上限のために不足した件数を Result_Envelope の警告に含める。
10. IF 生成のやり直しを上限まで行った後も、Generation_Mode に generate または from_bullets を指定した Generation_Job で文字数上限以下の Candidate が 1 件もない場合、または適用した Proofread_Level が standard か rewrite である proofread の Generation_Job で校正後の本文が文字数上限を超える場合、THEN THE Message_API SHALL Generation_Job を failed とし、HTTP ステータス 422【要確認】、エラーコード length_limit_unmet、retryable=false、Job_ID を含むエラー応答を返す。
11. WHEN 運用者が Platform_Profile の追加または変更を設定データに反映したとき、THE Message_API SHALL ソースコード、API のパス、リクエストと Result_Envelope の項目を変えずに、反映後に受け付けた Platform の一覧の要求と、生成と校正のリクエストに、反映した Platform_Profile を使う。
12. IF 適用した Proofread_Level が minimal で、校正後の本文に含むハッシュタグの数が対象 Platform のハッシュタグの数の上限を超える場合、THEN THE Message_API SHALL ハッシュタグを削らずに、上限と実際のハッシュタグの数を示す超過の警告を付けた Candidate を、状態が succeeded の Result_Envelope で返す。
13. IF 適用する Style_Parameters のハッシュタグの数が対象 Platform のハッシュタグの数の上限を超える場合、THEN THE Message_API SHALL ハッシュタグの数を上限の値に置き換えて適用し、置き換えたことを示す警告を Result_Envelope に含める。
14. IF Generation_Mode に generate または from_bullets を指定した Generation_Job の Candidate の文字数、または適用した Proofread_Level が standard か rewrite である proofread の Generation_Job の校正後の本文の文字数が、対象 Platform の文字数上限を超えた場合、THEN THE Message_API SHALL 上限を超えた Candidate を結果に含めず、Candidate 1 件につき最大 2 回まで生成をやり直す。

### Requirement 8: これまでに提示した文章（Message_History）の一覧と取得

**User Story:** End_User として、以前に作ってもらった文面を見返したり、今回の参考にする文を選んだりするために、これまでに提示された投稿文の一覧を見たい。Rails_App は採用・不採用を自分で管理し、文面は Message_API から取り出す。

#### Acceptance Criteria

1. WHEN API_Client が Owner_ID を指定して Message_History を検索したとき、THE Message_API SHALL HTTP ステータス 200 で、呼び出し元の API_Client と指定された Owner_ID に属する Message_History の Candidate だけを返し、該当する Candidate がない場合は空の一覧を返す。
2. IF Owner_ID を含まない、空文字列の Owner_ID を指定した、作成日時の範囲の終了日時が開始日時より前である、または 1 ページあたりの件数に 1 以上 100 以下の範囲外の値を指定した検索が要求された場合、THEN THE Message_API SHALL HTTP ステータス 400 と、問題のある項目ごとの項目名と理由を返し、検索結果を返さない。
3. THE Message_API SHALL 検索条件として、Platform の ID、作成日時の範囲の開始日時と終了日時、Event_Ref、1 文字以上 100 文字以下のキーワードを受け付ける。それぞれ 1 つずつ指定でき、どれも省略できる。開始日時と終了日時は、タイムゾーン付きの ISO 8601 形式で受け付け、どちらか一方だけの指定も受け付ける。
4. WHEN API_Client が Candidate_ID を指定して Candidate を取得し、その Candidate_ID が受け入れ基準 11 の条件に当たらないとき、THE Message_API SHALL HTTP ステータス 200 で、受け入れ基準 7 の項目に、ハッシュタグの一覧、文字数、警告、反映状況（Generation_Mode が from_bullets の場合）、変更一覧（Generation_Mode が proofread の場合）を加えた Candidate を返す。
5. THE Message_API SHALL 検索結果を Candidate の作成日時の新しい順に並べて返し、作成日時が同じ Candidate どうしは、同じ検索条件で検索するたびに同じ順に並べる。
6. THE Message_API SHALL 1 ページあたりの件数を 1 以上 100 以下の整数で受け付け、省略された場合は 20 件として検索結果をページに分け、次のページがある場合だけ、次のページを取得するためのカーソルを返す。
7. THE Message_API SHALL 検索結果の各項目に、Candidate_ID、Job_ID、本文、Generation_Mode、Platform、Event_Info のイベント名、Event_Ref、タイムゾーン付きの ISO 8601 形式の作成日時を含め、イベント名と Event_Ref のうち記録されていないものは値なしとして示す。
8. WHEN API_Client が検索条件を指定したとき、THE Message_API SHALL 指定されたすべての条件を満たす Candidate だけを返す。各条件で返す Candidate は次のとおりとする。Platform と Event_Ref は値が完全に一致するもの、作成日時の範囲は開始日時以上かつ終了日時以下のもの、キーワードは本文にキーワードと同じ文字列を含むものとする。
9. IF 指定されたカーソルが Message_API の発行したものでない場合、または呼び出し元とは異なる API_Client、異なる Owner_ID、もしくは異なる検索条件の検索で発行されたものである場合、THEN THE Message_API SHALL HTTP ステータス 400 を返し、検索結果を返さない。
10. WHEN API_Client が検索結果で返されたカーソルを、そのカーソルを発行した検索と同じ Owner_ID と検索条件とともに指定して検索したとき、THE Message_API SHALL カーソルを返したページの最後の Candidate に続く Candidate から次のページを返し、それまでのページで返した Candidate を重ねて返さない。
11. IF 指定された Candidate_ID の Candidate が、存在しない、呼び出し元の API_Client に属さない、要件 13 の受け入れ基準 8 で存在しないものとして扱う、または Owner_ID 単位のデータの削除の対象である場合、THEN THE Message_API SHALL どの場合にも同じエラーコードで HTTP ステータス 404 を返す。
12. THE Message_API SHALL Result_Envelope で API_Client に返したすべての Candidate を、Rails_App 側で採用されたかどうかにかかわらず、保持期間（要件 21）の間、Message_History の検索と Candidate の取得の対象にする。

### Requirement 9: Reference_Message を参考にした生成と校正

**User Story:** End_User として、自分のアカウントのいつもの書きぶりに近い文章を得るために、過去の投稿文を参考として指定して生成や校正をしてもらいたい。

#### Acceptance Criteria

1. WHEN API_Client が Candidate_ID を Reference_Message として指定したとき、THE Message_API SHALL 該当する Candidate の Platform にかかわらず、その Candidate の本文を Reference_Message として使う。
2. WHEN API_Client が本文を直接 Reference_Message として指定したとき（End_User が手直しした後の本文や、Rails_App にだけある過去の投稿文など）、THE Message_API SHALL 指定された本文を Reference_Message として使う。
3. THE Message_API SHALL Generation_Mode が generate、from_bullets、proofread の各リクエストで、Reference_Message を任意の項目として、Candidate_ID による指定と本文の直接指定を合わせて 0 件以上 5 件以下受け付け、6 件以上の指定を入力の検証の失敗として扱い、要件 14 の受け入れ基準 2 の形式で HTTP ステータス 400 を返す。
4. THE Message_API SHALL 直接指定する Reference_Message の本文を、1 件あたり 1 文字以上 5,000 文字以下で受け付け、この範囲外の本文を入力の検証の失敗として扱い、要件 14 の受け入れ基準 2 の形式で HTTP ステータス 400 を返す。
5. IF Reference_Message として指定された Candidate_ID のうち 1 件以上が、存在しない（要件 13 の受け入れ基準 8 と要件 21 の受け入れ基準 7 で存在しないものとして扱う Candidate を含む）、または呼び出し元の API_Client とリクエストの Owner_ID の組に属さない場合、THEN THE Message_API SHALL Generation_Job を作成せずに、HTTP ステータス 400、エラーコード reference_not_found、該当する Candidate_ID の一覧を返し、存在しない場合とほかの組に属する場合を区別しない同じ形の応答にする。
6. WHEN Message_API が Reference_Message を使って Candidate を生成または校正するとき、THE Message_API SHALL Reference_Message を文体と構成の手本としてだけ使い、Reference_Message に含まれるイベント名、日付、時刻、開催場所、URL のうち、今回のリクエストの Event_Info、Bullet_Points、Draft_Message のいずれにも含まれないものを Candidate の本文に含めない。
7. THE Message_API SHALL Result_Envelope の「使った Reference_Message」の一覧に、実際に使った Reference_Message ごとに、指定の方法（Candidate_ID による指定、本文の直接指定、要件 25 の自動選択のいずれか）、Candidate_ID による指定と自動選択の場合は Candidate_ID、実際に使った本文を含め、Reference_Message を 1 件も使わなかった場合は空の一覧を含める。
8. THE Message_API SHALL Reference_Message の言語、文字数、ハッシュタグの数にかかわらず、Candidate の本文に、適用した Style_Parameters の出力言語と要件 7 の Platform の制約を、Reference_Message を使わない場合と同じように適用する。

### Requirement 10: 追加指示による再生成

**User Story:** End_User として、最初から入力し直さずに望む文章に近づけるために、候補が気に入らないときは追加の指示を付けて作り直してもらいたい。

#### Acceptance Criteria

1. WHEN API_Client が元の Job_ID と追加指示を指定して再生成を要求したとき、THE Message_API SHALL 新しい Generation_Job を作成し、元の Generation_Job の Message_Type、Generation_Mode、Platform、Event_Info、Bullet_Points、Draft_Message、Proofread_Level、自由記述のスタイル指示、候補数、適用した Style_Parameters、使った Reference_Message のうち元の Generation_Job が持つものを引き継ぎ、そこに今回の追加指示を加える。元の Generation_Job も再生成で作られている場合は、その追加指示も引き継ぐ。
2. THE Message_API SHALL 再生成で作成した Generation_Job に、元の Job_ID を親 Job_ID として記録し、その Generation_Job の Result_Envelope に親 Job_ID を含める。
3. WHEN API_Client が再生成のリクエストで Style_Parameters の項目、候補数、または Reference_Message を指定したとき、THE Message_API SHALL 指定された項目には指定された値を使い、指定されなかった項目には元の Generation_Job から引き継いだ値を使う（Reference_Message は、引き継いだ一覧の全体を指定された一覧に置き換える）。
4. WHEN API_Client が元の Generation_Job の Candidate_ID を 1 つ指定して再生成を要求したとき、THE Message_API SHALL 指定された Candidate の本文を、追加指示に従って書き直す対象として使う。
5. THE Message_API SHALL 再生成のリクエストで、追加指示を必須の項目として、1 文字以上 500 文字以下の文字列で受け付ける。
6. IF 元の Generation_Job が存在しない（保持期間の経過、または Owner_ID 単位の削除の受付によって消えた場合を含む）、または呼び出し元の API_Client と、リクエストで指定された Owner_ID の組に属さない場合、THEN THE Message_API SHALL 新しい Generation_Job を作成せずに、HTTP ステータス 404 を返す。
7. IF 元の Generation_Job の状態が queued、processing、failed のいずれかである場合、THEN THE Message_API SHALL 新しい Generation_Job を作成せずに、HTTP ステータス 409 とエラーコード parent_job_not_succeeded を返し、retryable を、元の状態が queued または processing なら true、failed なら false にする。
8. IF 再生成のリクエストで指定された Candidate_ID が元の Generation_Job の Candidate でない場合、THEN THE Message_API SHALL 新しい Generation_Job を作成せずに、HTTP ステータス 400 とエラーコード candidate_not_in_parent_job を返す。
9. WHEN Message_API が再生成で新しい Generation_Job を作成したとき、THE Message_API SHALL 元の Generation_Job の Result_Envelope と Candidate を、再生成の処理では変更しない。

### Requirement 11: これまでに提示した案との重複の回避

**User Story:** End_User として、作り直しを頼んだときや、同じイベントで改めて依頼したときに、前に見た案と同じ文面を再び出されたくない。毎回、新しい案を見比べられるからである。

#### Acceptance Criteria

1. WHEN Message_API が、Generation_Mode が generate または from_bullets の Generation_Job で Candidate を生成するとき、THE Message_API SHALL 次のどちらかに当たる Message_History の Candidate を作成日時の新しい順に最大 20 件選び（以下、比較対象の Candidate）、その本文を、同じ文面を出さないための既出の案として生成モデルへの指示に含める。【要確認】
   - 再生成で作成した Generation_Job の場合: 親 Job_ID をさかのぼってたどれるすべての Generation_Job の Candidate
   - 入力の Event_Info に Event_Ref がある場合: 呼び出し元の API_Client、リクエストの Owner_ID、Event_Ref がすべて一致する Candidate
2. THE Message_API SHALL 比較対象の Candidate を、呼び出し元の API_Client とリクエストの Owner_ID の組に属する Candidate だけから選び、要件 13 の受け入れ基準 8 と要件 21 の受け入れ基準 7 で存在しないものとして扱う Candidate を含めない。
3. THE Message_API SHALL Generation_Mode が generate または from_bullets の Generation_Job で返す Candidate の本文を、比較対象のどの Candidate の本文とも、前後の空白文字を除いて比べたときに異なる文字列にする。
4. IF 生成した Candidate の本文が、比較対象の Candidate の本文と、前後の空白文字を除いて比べたときに同じ文字列である場合、THEN THE Message_API SHALL その Candidate を結果に含めず、要件 7 の受け入れ基準 14 のやり直しと合わせて Candidate 1 件につき最大 2 回まで生成をやり直す。
5. IF やり直しを上限まで行った後も、比較対象の Candidate と重ならない Candidate が 1 件以上あるものの候補数に満たない場合、THEN THE Message_API SHALL 重ならない Candidate だけを状態が succeeded の Result_Envelope で返し、比較対象の Candidate と重なったために不足した件数を Result_Envelope の警告に含める。
6. IF やり直しを上限まで行った後も、比較対象の Candidate と重ならない Candidate が 1 件もない場合、THEN THE Message_API SHALL Generation_Job を failed とし、HTTP ステータス 422【要確認】、エラーコード no_new_candidate、retryable=false、Job_ID を含むエラー応答を返す。
7. THE Message_API SHALL Generation_Mode が proofread の Generation_Job には受け入れ基準 1 と 3〜6 を適用せず、比較対象の Candidate と同じ文字列になることを理由に校正後の本文を変えない。
8. THE Message_API SHALL 比較対象として選んだ Candidate の Candidate_ID の一覧を、その Generation_Job に記録する。

### Requirement 12: Event_Info との整合性の確認

**User Story:** End_User として、誤った日時や URL を投稿してしまう事故を防ぐために、生成された文の日時や URL がイベント情報と食い違っていないかを知りたい。

#### Acceptance Criteria

1. THE Message_API SHALL Candidate の本文に記載する日付、時刻、URL を、Generation_Job の入力の Event_Info、Bullet_Points、Draft_Message のいずれかに含まれる値と一致するものに限り、Reference_Message だけに含まれる日付、時刻、URL を記載しない。
2. WHEN Message_API が、入力に Event_Info を含む Generation_Job で Candidate を生成したとき、THE Message_API SHALL Candidate の本文から日付、時刻、URL を取り出し、Event_Info の開始日時、終了日時、URL、追加項目の値に含まれる日付、時刻、URL と照合する。取り出す対象は次の 3 種類とする。
   - 日付: 月と日を半角または全角の数字で表した表記（例: 2025年5月10日、5月10日、5/10、2025-05-10）。「明日」「今週末」のように数字を使わない表現は含まない。
   - 時刻: 時を数字で表した表記（例: 14:00、14時30分、午後2時）。
   - URL: http:// または https:// で始まり、空白、改行、ASCII 以外の文字のいずれかの直前で終わる文字列。
3. IF Candidate の本文から取り出した日付、時刻、または URL について、Event_Info の開始日時、終了日時、URL、追加項目の値に同じ種類の値が 1 つ以上あり、そのどれとも一致しない場合、THEN THE Message_API SHALL 一致しない箇所ごとに 1 件、種別が不一致の Consistency_Warning を Candidate に付ける。【要確認】
4. IF Event_Info に開始日時があり、Candidate の本文に開始日時の日付と一致する日付、または開始日時の時刻と一致する時刻がない場合、または Event_Info に URL があり、Candidate の本文に Event_Info の URL と一致する URL がない場合、THEN THE Message_API SHALL 該当する項目（開始日時、URL）ごとに 1 件、種別が記載漏れの Consistency_Warning を Candidate に付ける。
5. THE Message_API SHALL 各 Consistency_Warning に、次の値を含める。
   - すべての Consistency_Warning: 種別（不一致または記載漏れ）、照合の対象（Candidate の本文または Draft_Message）、Event_Info 側の項目名（追加項目の場合はキー）と値。種別が不一致の場合は、同じ種類の値をすべて含める。
   - 種別が不一致の場合だけ: 値の種類（日付、時刻、URL）、該当文字列、照合の対象の先頭から数えた Unicode コードポイント単位の開始位置と終了位置。
6. WHEN Message_API が、Generation_Mode が proofread で入力に Event_Info を含む Generation_Job を処理したとき、THE Message_API SHALL Draft_Message も Candidate の本文と同じ規則で照合し、Draft_Message についての Consistency_Warning を Candidate ではなく Result_Envelope の警告に含める。
7. THE Message_API SHALL Consistency_Warning の有無と件数にかかわらず、Candidate を Result_Envelope に含め、Consistency_Warning を理由に Candidate を除いたり Generation_Job を failed にしたりしない。
8. THE Message_API SHALL 日付と時刻の一致を次の規則で判定する。比べる相手の値にタイムゾーンが付いている場合は、そのタイムゾーンで表した値と比べる。
   - 日付: 年・月・日が等しいときに一致とみなす。本文に年の記載がない場合は、月・日だけを比べる。本文の日付に曜日が添えてある場合は、その曜日が相手の日付の曜日と等しいことも条件とする。
   - 時刻: 午前・午後の付いた表記を 24 時間制に直し、時と分が等しいときに一致とみなす。分の記載がない場合は 0 分として比べる。
9. THE Message_API SHALL URL を、スキームとホスト名の英字の大文字・小文字の違いだけを無視し、それ以外の文字列が完全に等しいときに一致とみなす。
10. IF Generation_Job の入力に Event_Info が含まれない場合、THEN THE Message_API SHALL 日付、時刻、URL の照合を行わず、Consistency_Warning を Candidate にも Result_Envelope にも付けない。

### Requirement 13: 入力と出力の安全性

**User Story:** 運用者として、不適切な投稿文が Rails_App で End_User に示されることを防ぐために、不適切な入力と出力を検出したい。

**注記（初版では作らない）:** 本要件は、あとで有効にする要件として先に定めておく（Introduction の「初版に含まないもの」を参照）。初版では Content_Policy の検査を行わず（素通り）、エラーコード content_policy_violation と content_check_unavailable を API 契約に予約するだけにする。そのため、以下の各受け入れ基準は、いずれも「Content_Policy の検査が有効な場合」にだけ適用する。

#### Acceptance Criteria

1. WHEN Message_API が、入力の検証に合格した生成、校正、または再生成のリクエストを受け付けたとき、THE Message_API SHALL Candidate を生成する前に、Generation_Job の入力に含まれる次の内容を Content_Policy に照らして検査する: Event_Info のすべての項目（追加項目のキーと値を含む）、Bullet_Points のすべての項目、Draft_Message、Reference_Message（直接指定された本文と、Candidate_ID の指定で得た本文を含む）、自由記述のスタイル指示、追加指示。再生成では、元の Generation_Job から引き継いだ入力も検査の対象に含める。
2. IF 受け付け時の検査で、入力のいずれかが Content_Policy に違反している場合、THEN THE Message_API SHALL Candidate を生成せずに Generation_Job を failed とし、HTTP ステータス 422【要確認】で、次の項目を含むエラー応答を返す: エラーコード content_policy_violation、検出したすべての違反について Content_Policy に定めた違反の分類、違反を検出した入力項目の名前（Bullet_Points と Reference_Message では何件目かを含む）、retryable=false、Job_ID。
3. IF 生成、校正、または再生成で生成した Candidate の一部の本文が Content_Policy に違反し、違反していない Candidate が 1 件以上残る場合、THEN THE Message_API SHALL 違反した Candidate を Result_Envelope から除き、残った Candidate と、除いた件数と違反の分類を示す警告を、状態 succeeded の Result_Envelope で返す。警告には、除いた Candidate の本文を含めない。
4. IF 生成、校正、または再生成で生成したすべての Candidate の本文が Content_Policy に違反している場合（Generation_Mode が proofread で、校正後の Candidate 1 件が違反している場合を含む）、THEN THE Message_API SHALL Result_Envelope に Candidate を含めずに Generation_Job を failed とし、HTTP ステータス 422【要確認】で、次の項目を含むエラー応答を返す: エラーコード content_policy_violation、Content_Policy に定めた違反の分類、retryable=false【要確認】、Job_ID。
5. IF Event_Info、Bullet_Points、Draft_Message、Reference_Message、または要件 11 の比較対象の Candidate の本文の中に、候補数、Platform、Generation_Mode、Proofread_Level、Style_Parameters の変更、または Content_Policy の検査の省略を求める文が含まれる場合、THEN THE Message_API SHALL その文を生成への指示として扱わず、生成の素材として扱う。そのうえで、リクエストで指定した値（省略した項目は既定値）に従って Candidate を生成し、受け付け時の検査と出力の検査を行う。
6. THE Message_API SHALL 自由文で受け付ける入力のうち、自由記述のスタイル指示と追加指示だけを、Style_Parameters とあわせて生成への指示として扱う。
7. IF Content_Policy の検査を完了できない場合、THEN THE Message_API SHALL 検査を終えていない入力から Candidate を生成せず、検査を終えていない Candidate を Result_Envelope に含めずに、Generation_Job を failed とする。エラー応答には、HTTP ステータス 503、検査を完了できなかったことを示すエラーコード content_check_unavailable、retryable=true、Job_ID を含める。【要確認】
8. THE Message_API SHALL Content_Policy の違反によって結果から除いた Candidate を、Job_ID による取得、Message_History の検索、Candidate の取得、Reference_Message としての指定、要件 11 の比較対象の Candidate の選択のいずれでも、存在しない Candidate として扱う。

### Requirement 14: 入力の検証とエラー応答

**User Story:** Rails_Job の開発者として、Rails_Job の再試行の処理を正しく組むために、エラーの原因と、再試行してよいかどうかを機械的に判定したい。

#### Acceptance Criteria

1. THE Message_API SHALL HTTP ステータスが 4xx または 5xx のすべての応答を、OpenAPI 3 形式の API 定義に列挙した値のいずれかであるエラーコード、説明文、再試行の可否を示す retryable（true または false）、発行済みの場合の Job_ID を含む共通の形式で返す。
2. IF リクエスト本文を解釈できない場合、またはリクエストに必須項目の欠落、型の不一致、形式の不一致、受け付ける範囲を外れた文字数・件数・数値のいずれかがある場合、THEN THE Message_API SHALL HTTP ステータス 400 とエラーコード invalid_request を返し、検出したすべての問題について、問題のある項目をリクエスト内で一意に特定できる名前と理由を 1 回の応答に含める。ただし、要件 5 の受け入れ基準 11、要件 6 の受け入れ基準 11、本要件の受け入れ基準 4 の unsupported_value、要件 17 の受け入れ基準 2 の unsupported_delivery_mode、要件 18 の受け入れ基準 8 の invalid_callback_url に当たる問題は、それぞれの基準のエラーコードで返す。1 つのリクエストでエラーコードの異なる問題を検出した場合は、それぞれの基準より優先して invalid_request を返し、検出したすべての問題を 1 回の応答に含める。このとき、invalid_request 以外のエラーコードに当たる問題には、項目名と理由に加えて、そのエラーコードと、その基準で返すと定めた値（対応している値の一覧など）を含める。【要確認】
3. IF 生成、校正、または再生成のリクエストが基準 2、4、7 のいずれかの検証に失敗した場合、または存在しない、もしくは呼び出し元が参照できない Style_Preset の ID、Reference_Message の Candidate_ID、再生成の元の Job_ID を指定している場合、または稼働中の版が対応していない Delivery_Mode を指定している場合、THEN THE Message_API SHALL Generation_Job を作成せず、Job_ID を含まないエラー応答を返す。
4. IF Message_Type、Platform、Generation_Mode、または Proofread_Level に、稼働中の版が対応していない値が指定された場合、THEN THE Message_API SHALL HTTP ステータス 400、エラーコード unsupported_value、対応していない値が指定された項目の名前、その項目で対応している値の一覧を返す。
5. IF 生成モデルの呼び出しが、接続の失敗、生成モデル側の呼び出し量の制限、または生成モデル側のサーバの障害によって失敗した場合、THEN THE Message_API SHALL Generation_Job を failed とし、HTTP ステータス 503、エラーコード model_unavailable、retryable=true、Job_ID を返す。
6. THE Message_API SHALL Event_Info の各項目を、Event_Ref は 100 文字以下、イベント名は 1 文字以上 200 文字以下、開催場所は 500 文字以下、概要は 5,000 文字以下、URL は 2,048 文字以下、対象者は 500 文字以下、主催者は 200 文字以下、追加項目は 20 組以下で各組のキーが 1 文字以上 100 文字以下、値が 500 文字以下の範囲で受け付ける。
7. IF リクエスト本文が 256 KB（262,144 バイト）を超える場合、THEN THE Message_API SHALL HTTP ステータス 413 とエラーコード request_too_large を返す。
8. THE Message_API SHALL 次のエラー応答だけで retryable を true にし、ほかのエラー応答では retryable を false にする: HTTP ステータスが 429 のエラー応答（エラーコード daily_quota_exceeded の場合を除く）、HTTP ステータスが 503 または 504 のエラー応答、元の Generation_Job の状態が queued または processing のときに要件 10 の受け入れ基準 7 で返すエラーコード parent_job_not_succeeded のエラー応答。【要確認】
9. WHEN Generation_Job が failed になったとき、THE Message_API SHALL その Generation_Job の Result_Envelope のエラーに、同期レスポンスのエラー応答で返すものと同じエラーコードと retryable を含める。
10. THE Message_API SHALL 入力の項目の文字数の上限と下限を、Unicode コードポイントの数で判定する。

### Requirement 15: 再送への対応（冪等性）

**User Story:** Rails_Job の開発者として、通信エラーで同じ依頼を再送しても、生成が二重に行われないようにしたい。Rails_Job を安全に再試行でき、重複した候補と余分な生成の費用を防げるからである。

#### Acceptance Criteria

1. THE Message_API SHALL 生成、校正、再生成の各リクエストで、大文字と小文字を区別する 1 文字以上 255 文字以下の文字列を Idempotency_Key として必須の項目で受け付け、Idempotency_Key の欠落、空文字列、255 文字を超える値を要件 14 の入力の検証の失敗として扱う。
2. THE Message_API SHALL Idempotency_Key を、API_Client ごとに独立して（ほかの API_Client が送った同じ値の Idempotency_Key とは照合せずに）、最初に受信した時刻から 24 時間（以下、Idempotency_Key の保持期間）、最初のリクエストの操作の種類（生成、校正、再生成）とリクエスト本文とともに保持し、再送や新しい試行があっても保持期間を延ばさない。
3. WHEN Idempotency_Key の保持期間内に、状態が succeeded の Generation_Job に対応付いた Idempotency_Key で、同じ操作の種類と同じリクエスト本文のリクエストが再送されたとき、THE Message_API SHALL 新しい Generation_Job を作成せず、生成モデルも呼び出さずに、既存の Generation_Job の Result_Envelope を、同じ Job_ID と同じ Candidate_ID のまま HTTP ステータス 200 で返す。
4. WHEN Idempotency_Key の保持期間内に、retryable=false のエラーで failed になった Generation_Job に対応付いた Idempotency_Key で、同じ操作の種類と同じリクエスト本文のリクエストが再送されたとき、THE Message_API SHALL 新しい Generation_Job を作成せず、最初の応答と同じ HTTP ステータス、エラーコード、Job_ID を含むエラー応答を返す。
5. WHILE ある Idempotency_Key に対応付いた Generation_Job が queued または processing の状態にある間、WHEN 同じ Idempotency_Key で、同じ操作の種類と同じリクエスト本文のリクエストが再送されたとき、THE Message_API SHALL 新しい Generation_Job を作成せず、処理の完了を待たずに、その Job_ID と現在の状態を含む Result_Envelope を HTTP ステータス 202 で返す。
6. IF Idempotency_Key の保持期間内に、retryable=true のエラーで failed になった Generation_Job に対応付いた Idempotency_Key で、同じ操作の種類と同じリクエスト本文のリクエストが再送された場合、THEN THE Message_API SHALL 再送を新しい試行として処理して新しい Job_ID の Generation_Job を作成し、以後その Idempotency_Key を新しい Generation_Job に対応付ける。
7. IF Idempotency_Key の保持期間内に、同じ Idempotency_Key で、最初のリクエストと操作の種類が異なる、またはリクエスト本文の項目か値が 1 つ以上異なる（項目の並び順と空白だけの違いは異なるとみなさない）リクエストが送信された場合、THEN THE Message_API SHALL Generation_Job を作成せず、HTTP ステータス 409、エラーコード idempotency_key_conflict、retryable=false を返す。【要確認】
8. WHEN Message_API が、同じ API_Client から、同じ Idempotency_Key、同じ操作の種類、同じリクエスト本文のリクエストを、どれにも応答を返す前に複数受信したとき、THE Message_API SHALL Generation_Job を 1 件だけ作成し、それらのリクエストへのすべての応答に同じ Job_ID を含める。
9. IF 保持中でない Idempotency_Key を付けたリクエストに対して、Message_API が Generation_Job を作成せずにエラー応答を返した場合（例: 要件 14 の入力の検証の失敗、要件 22 の呼び出し量の制限）、THEN THE Message_API SHALL その Idempotency_Key を保持せず、同じ Idempotency_Key の次のリクエストを初めて受信したリクエストとして処理する。
10. WHEN Idempotency_Key の保持期間を過ぎた Idempotency_Key を付けたリクエストを受信したとき、THE Message_API SHALL 以前のリクエストと照合せずに新しいリクエストとして処理し、新しい Job_ID の Generation_Job を作成する。
11. IF 受け入れ基準 3、4、5 のいずれかに当たる再送で、その Idempotency_Key に対応付いた Generation_Job が Owner_ID 単位のデータの削除（要件 21 の受け入れ基準 6）の対象である場合、THEN THE Message_API SHALL 受け入れ基準 3、4、5 に代えて、既存の Generation_Job の Result_Envelope もエラー応答も返さず、新しい Generation_Job を作成せずに、HTTP ステータス 404 を返す。

### Requirement 16: 初版の同期レスポンス

**User Story:** Rails_Job の開発者として、コールバックを受け取るエンドポイントを Rails_App に作らずに連携を始めるために、初版では 1 回の HTTP 呼び出しで結果を受け取りたい。

#### Acceptance Criteria

1. WHEN API_Client が、Delivery_Mode に sync を指定した、または Delivery_Mode を省略した生成、校正、または再生成のリクエストを送信し、Message_API が Generation_Job を作成したとき、THE Message_API SHALL Generation_Job が succeeded または failed になるまで応答を返さずに待ち、その Generation_Job の Result_Envelope を、そのリクエストへの HTTP レスポンスの本文で返す。
2. WHEN Delivery_Mode が sync の Generation_Job が succeeded になったとき、THE Message_API SHALL 警告の有無にかかわらず、HTTP ステータス 200 と、状態が succeeded で Candidate を 1 件以上含む Result_Envelope を返す。
3. THE Message_API SHALL Delivery_Mode が sync、Generation_Mode が generate、候補数が 3 件で、succeeded になったリクエストについて、Message_API がリクエストを受信してから HTTP レスポンスを送り終えるまでの時間の 95 パーセンタイルを、1 秒あたり 1 件以下の呼び出し量で連続して送った 100 件以上のリクエストで測って 20 秒以内にする。
4. THE Message_API SHALL Sync_Timeout を、Message_API がリクエストを受信した時点から数え、初期値を 25 秒、運用者が設定で変えられる範囲を 20 秒以上 60 秒以下にする。【要確認】
5. IF Delivery_Mode が sync の Generation_Job が Sync_Timeout 以内に succeeded または failed にならない場合、THEN THE Message_API SHALL Generation_Job を、その時点の状態が queued と processing のどちらであっても failed とし、Sync_Timeout を過ぎてから 1 秒以内に、HTTP ステータス 504、エラーコード timeout、retryable=true、Job_ID を返す。
6. IF Delivery_Mode が sync の Generation_Job が failed になった場合、THEN THE Message_API SHALL failed にした原因について定めた HTTP ステータス（要件 7 の受け入れ基準 10、要件 11 の受け入れ基準 6、要件 13 の受け入れ基準 2、4、7、要件 14 の受け入れ基準 5、本要件の受け入れ基準 5 のうち、原因に当たる基準によるもの）で、状態が failed で、エラーコード、説明文、retryable からなるエラーと Job_ID を含む Result_Envelope を、そのリクエストへの HTTP レスポンスの本文で返す。
7. IF Sync_Timeout を過ぎて failed にした Generation_Job について、その後に生成の処理が終わった場合、THEN THE Message_API SHALL Generation_Job の状態を failed、エラーコードを timeout のまま保ち、その処理で生成した投稿文を Job_ID による取得と Message_History の検索の結果に含めない。
8. IF Delivery_Mode が sync のリクエストで、Message_API が応答を返す前に API_Client が接続を切った場合、THEN THE Message_API SHALL Generation_Job の処理を続け、succeeded または failed になった結果を Generation_Job に記録する。

### Requirement 17: 返し方を後から追加できる API 契約

**User Story:** Message_API の開発者として、初版の API 契約を変えずに結果の返し方を追加したい。コールバックや Pub/Sub に移るときの Rails_Job 側の変更を、返し方の切り替えだけに抑えるためである。

#### Acceptance Criteria

1. THE Message_API SHALL 初版から、生成、校正、再生成の各リクエストで、sync、callback、pubsub のいずれかの値をとる Delivery_Mode を任意の項目として受け付ける。
2. IF 稼働中の版が対応していない Delivery_Mode（初版では callback と pubsub）、または sync、callback、pubsub 以外の値が Delivery_Mode に指定された場合、THEN THE Message_API SHALL Generation_Job を作成せず、HTTP ステータス 400、エラーコード unsupported_delivery_mode、retryable=false、稼働中の版が対応している Delivery_Mode の一覧を返す。
3. THE Message_API SHALL 同期レスポンスの本文、HTTP ステータス 202 の応答の本文、Job_ID による取得の結果、コールバックの本文、Completion_Event に含める Result_Envelope のどれにも、Result_Envelope のすべての項目を同じ項目名と型で含める。
4. WHEN API_Client が Job_ID を指定して Generation_Job を取得したとき、THE Message_API SHALL Delivery_Mode が sync、callback、pubsub のどれであっても、またコールバックの送信や Completion_Event の発行が成功したかどうかにかかわらず、取得した時点の状態（queued、processing、succeeded、failed のいずれか）を持つ Result_Envelope を返す。
5. THE Message_API SHALL ヘルスチェックを除くすべての API のパスにメジャーバージョンを含め、初版のメジャーバージョンを 1 にする。
6. THE Message_API SHALL 同じメジャーバージョンの中では、任意のリクエストの項目、レスポンスの項目、項目の値の選択肢を追加するだけで API を拡張し、既存のパスと項目の削除、項目名と型の変更、任意の項目の必須化を行わない。
7. THE Message_API SHALL ヘルスチェックを含むすべての操作について、パス、リクエストとレスポンスの項目、各項目の型と必須かどうか、Delivery_Mode の値、Result_Envelope の形式、エラー応答の形式を記述した OpenAPI 3 形式の API 定義をメジャーバージョンごとに提供し、実際のリクエストの検証とレスポンスをその API 定義と一致させる。
8. THE Message_API SHALL 生成、校正、再生成の各リクエストで、Delivery_Mode と Callback_URL を除く項目の項目名、型、必須かどうかを、Delivery_Mode の値によって変えない。
9. THE Message_API SHALL 同じ Generation_Job の状態が succeeded または failed になった後に返す Result_Envelope では、Job_ID、状態、Candidate の一覧、警告、エラーの値を、同期レスポンス、Job_ID による取得、コールバック、Completion_Event のどれで返すかにかかわらず同じにする。
10. THE Message_API SHALL 状態が failed の Result_Envelope のエラーに、エラーコード、説明文、retryable を含める。

### Requirement 18: 次版のコールバックによる返却

**User Story:** Rails_Job の開発者として、生成の完了まで HTTP の接続を保ったまま待たずに済むように、次版では処理の完了を HTTP POST のコールバックで受け取りたい。

#### Acceptance Criteria

1. WHERE Callback_Delivery が有効な場合、WHEN API_Client が Delivery_Mode に callback を指定し、Callback_URL を含むリクエストを送信したとき、THE Message_API SHALL Generation_Job を queued の状態でキューに入れ、リクエストの受信から 95 パーセンタイルで 2 秒以内に、HTTP ステータス 202 と、Job_ID と状態 queued を含む Result_Envelope を返す。
2. WHERE Callback_Delivery が有効な場合、WHEN Delivery_Mode が callback の Generation_Job が succeeded または failed になったとき、THE Message_API SHALL 状態が変わってから 5 秒以内に、その時点で Job_ID による取得が返すものと同じ Result_Envelope を本文とする HTTP POST を、Callback_URL に送信し始める。
3. WHERE Callback_Delivery が有効な場合、THE Message_API SHALL 最初の送信と再送のそれぞれに、その送信の時刻と、送信時刻と本文を対象に API_Client ごとの署名用シークレットで計算した署名を付ける。
4. WHERE Callback_Delivery が有効な場合、THE Message_API SHALL 各コールバックに Generation_Job ごとに一意の配信 ID を付け、再送には最初の送信と同じ配信 ID を付ける。
5. WHERE Callback_Delivery が有効な場合、IF コールバックの送信を始めてから 10 秒以内に Callback_URL から 2xx のステータスを受け取れなかった場合、THEN THE Message_API SHALL リダイレクトの応答を受けてもリダイレクト先には送信せず、2xx のステータスを受け取るまで、最初の送信とは別に最大 5 回コールバックを再送する。
6. WHERE Callback_Delivery が有効な場合、IF 5 回目の再送でも、送信を始めてから 10 秒以内に 2xx のステータスを受け取れなかった場合、THEN THE Message_API SHALL Generation_Job の通知状態を delivery_failed として記録し、その Generation_Job のコールバックの送信をやめる。
7. WHERE Callback_Delivery が有効な場合、THE Message_API SHALL スキームが HTTPS で、運用者がその API_Client に登録したホスト名のいずれかとホスト名が完全に一致し、長さが 2,048 文字以下の URL だけを、Callback_URL として受け付ける。
8. WHERE Callback_Delivery が有効な場合、IF Delivery_Mode に callback を指定したリクエストで、Callback_URL が欠けている、スキームが HTTPS でない、ホスト名がその API_Client に登録されたホスト名のどれとも完全には一致しない、または長さが 2,048 文字を超える場合、THEN THE Message_API SHALL HTTP ステータス 400 とエラーコード invalid_callback_url を返す。
9. WHERE Callback_Delivery が有効な場合、THE Message_API SHALL コールバックの再送を、直前の送信を始めた時刻から、1 回目は 30 秒以上、2 回目以降は直前の間隔の 2 倍以上空けて始め、5 回目の再送を最初の送信を始めてから 1 時間以内に始める。
10. WHERE Callback_Delivery が有効な場合、IF Delivery_Mode が callback の Generation_Job が processing になってから 10 分以内に succeeded または failed にならない場合、THEN THE Message_API SHALL その Generation_Job を failed とし、エラーコード timeout と retryable=true を記録する。
11. WHERE Callback_Delivery が有効な場合、THE Message_API SHALL コールバックの送信が成功したか失敗したかによって、Generation_Job の状態と Result_Envelope の内容を変えない。

### Requirement 19: 将来版の Pub/Sub による返却

**User Story:** Rails_App の開発者として、将来は Rails_App 側のバックグラウンドジョブが完了イベントを購読して結果を受け取れるようにしたい。Callback_URL を公開せずに結果を受け取れ、複数の処理で同じ完了イベントを使えるからである。

#### Acceptance Criteria

1. WHERE PubSub_Delivery が有効な場合、WHEN API_Client が Delivery_Mode に pubsub を指定した生成、校正、または再生成のリクエストを送信したとき、THE Message_API SHALL Generation_Job を queued の状態でキューに入れ、HTTP ステータス 202 と、Job_ID と状態 queued を含む Result_Envelope を返す。
2. WHERE PubSub_Delivery が有効な場合、WHEN Delivery_Mode が pubsub の Generation_Job が succeeded または failed になったとき、THE Message_API SHALL 状態が変わってから 10 秒以内に、その Generation_Job の Completion_Event を発行する。
3. WHERE PubSub_Delivery が有効な場合、THE Message_API SHALL Completion_Event に、Generation_Job ごとに異なるイベント ID、Job_ID、状態（succeeded または failed）、API_Client の識別子、リクエストで指定された場合の Correlation_ID、Result_Envelope を含める。
4. WHERE PubSub_Delivery が有効な場合、IF Result_Envelope を含めた Completion_Event の大きさが 256 KB を超える場合、THEN THE Message_API SHALL Result_Envelope だけを除き、代わりに、結果を Job_ID による取得で得る必要があることを示す項目を含めた Completion_Event を発行する。
5. WHERE PubSub_Delivery が有効な場合、THE Message_API SHALL 各 API_Client の購読者に、その API_Client に属する Generation_Job の Completion_Event だけを届ける。
6. WHERE PubSub_Delivery が有効な場合、THE Message_API SHALL 1 つの API_Client に属する Generation_Job の Completion_Event を、その API_Client の最大 5 つの購読者のそれぞれに、同じイベント ID と同じ内容で届ける。
7. WHERE PubSub_Delivery が有効な場合、IF Completion_Event の発行に失敗した場合、THEN THE Message_API SHALL 同じイベント ID の Completion_Event を、最大 5 回まで、前回の 2 倍以上の間隔を空けて発行し直す。
8. WHERE PubSub_Delivery が有効な場合、IF 5 回発行し直しても Completion_Event の発行に成功しない場合、THEN THE Message_API SHALL Generation_Job の状態と結果を変えずに、Generation_Job の通知状態を delivery_failed として記録する。
9. WHERE PubSub_Delivery が有効な場合、WHEN Completion_Event の発行後に API_Client が同じ Job_ID で Generation_Job を取得したとき、THE Message_API SHALL Completion_Event に含めた状態と同じ状態の Result_Envelope を返す。

### Requirement 20: メッセージの種類の拡張

**User Story:** Message_API の開発者として、同じ Message_API を SNS 以外の用途にも使えるように、SNS 投稿文以外の種類のメッセージを後から追加したい。

#### Acceptance Criteria

1. THE Message_API SHALL 生成と校正の各リクエストで、Message_Type を任意の項目として受け付ける。
2. WHEN API_Client が Message_Type の項目を含めずに生成または校正のリクエストを送信したとき、THE Message_API SHALL 設定データで Message_Type を追加した後も、Message_Type を sns_post として処理する。
3. THE Message_API SHALL 初版で対応する Message_Type を sns_post だけにし、sns_post と完全に一致しない値を未対応の Message_Type として扱う。
4. THE Message_API SHALL Message_Type ごとに、受け付ける入力項目、Candidate に課す出力の制約、使える Platform の一覧を設定データとして定義する。
5. THE Message_API SHALL ソースコード、API のパス、Result_Envelope の項目を変えずに、設定データの追加だけで Message_Type を増やせるようにする。
6. THE Message_API SHALL Generation_Job の処理に使った Message_Type を Result_Envelope に含める。
7. IF 指定された Platform が、処理に使う Message_Type で使える Platform の一覧に含まれない場合、THEN THE Message_API SHALL その Platform を未対応の Platform として扱い、要件 14 の受け入れ基準 4 の対応している値の一覧には、その Message_Type で使える Platform を示す。
8. WHEN Message_API が再生成の Generation_Job を作成したとき、THE Message_API SHALL 新しい Generation_Job の Message_Type を、元の Generation_Job の Message_Type と同じにする。

### Requirement 21: データの保存と削除

**User Story:** 運用者として、生成の入力と結果を一定期間保存し、求めに応じて削除したい。過去の投稿文の参照と、End_User の退会時のデータ削除の両方に対応するためである。

#### Acceptance Criteria

1. THE Message_API SHALL 作成したすべての Generation_Job について、状態にかかわらず、Generation_Job の入力（Event_Info、Bullet_Points、Draft_Message、Reference_Message、自由記述のスタイル指示、追加指示を含む）、適用した Style_Parameters、Candidate を保存データとして保存し、Candidate は Rails_App 側で採用されたかどうかにかかわらず保存する。
2. THE Message_API SHALL 保存データを保持する AWS 上のすべてのストレージで、保存データを暗号化した状態で保存する。
3. THE Message_API SHALL 運用者が、保存データの保持期間を API_Client ごとに、1 日以上 3,650 日以下の整数の日数で設定できるようにする。
4. WHEN 運用者が保持期間を指定せずに API_Client を登録したとき、THE Message_API SHALL その API_Client の保持期間を 365 日にする。
5. WHEN Generation_Job の作成日時から、その Generation_Job が属する API_Client に現在設定されている保持期間が過ぎたとき、THE Message_API SHALL 過ぎた時点から 24 時間以内に、その Generation_Job と、その Generation_Job の Candidate を削除する。
6. WHEN API_Client が Owner_ID を指定してデータの削除を要求したとき、THE Message_API SHALL 受付から 24 時間以内に、呼び出し元の API_Client と指定された Owner_ID の組に属し、受付の時点までに作成された Generation_Job（受付の時点で queued または processing の状態にあるものを含む）と、その Generation_Job の Candidate を削除する。
7. WHEN Message_API が Owner_ID 単位のデータの削除を受け付けたとき、THE Message_API SHALL 受付の応答を返した時点から、削除の対象のデータを存在しないデータとして扱う。対象の操作は、Job_ID による取得、Message_History の検索、Candidate の取得、Reference_Message としての Candidate_ID の指定、再生成での元の Job_ID の指定、要件 11 の比較対象の Candidate の選択とする。
8. IF 運用者が、1 日以上 3,650 日以下の整数の日数ではない値を保持期間に設定しようとした場合、THEN THE Message_API SHALL 設定を拒否し、その API_Client のそれまでの保持期間を保つ。
9. IF API_Client が削除を要求した Owner_ID に、呼び出し元の API_Client に属する削除の対象のデータがない場合、THEN THE Message_API SHALL データがある場合と同じ受付の応答を返す。
10. IF 保持期間による削除が保持期間を過ぎた時点から 24 時間以内に、または Owner_ID 単位のデータの削除が受付から 24 時間以内に完了しない場合、THEN THE Message_API SHALL 運用者に通知し、削除が完了するまで削除の処理を続ける。

### Requirement 22: 呼び出し量の制限

**User Story:** 運用者として、API_Client ごとに呼び出しの量を制限したい。Rails_Job の誤作動で大量の呼び出しが起きても、ほかの API_Client の利用と生成モデルの費用への影響を抑えるためである。

#### Acceptance Criteria

1. THE Message_API SHALL 運用者が API_Client ごとに、1 秒あたりのリクエスト数の上限を 1 以上 1,000 以下の整数で設定できるようにし、上限を設定していない API_Client には 10 を適用する。
2. THE Message_API SHALL 運用者が API_Client ごとに、1 日あたりの Generation_Job の作成数の上限を 1 以上 1,000,000 以下の整数で設定できるようにし、上限を設定していない API_Client には 1,000 を適用する。
3. IF API_Client が 1 秒間に送信した、ヘルスチェックを除く認証に成功したリクエストの数が 1 秒あたりの上限を超えた場合、THEN THE Message_API SHALL 上限を超えた分のリクエストを Generation_Job を作成せずに拒否し、HTTP ステータス 429、エラーコード rate_limit_exceeded、retryable=true、再送できるまでの秒数を 1 以上の整数で示す Retry-After ヘッダを返す。
4. IF その日に作成した Generation_Job の数が 1 日あたりの上限に達している API_Client が、新しい Generation_Job を作成することになるリクエストを送信した場合、THEN THE Message_API SHALL Generation_Job を作成せずに、HTTP ステータス 429、エラーコード daily_quota_exceeded、retryable=false、上限がリセットされる日時（翌日の日本時間 0 時 0 分）をタイムゾーン付きの ISO 8601 形式で返す。
5. THE Message_API SHALL 1 日あたりの Generation_Job の作成数を、日本時間の 0 時 0 分から翌日の 0 時 0 分の直前までの間に新しく作成した Generation_Job の数として数え、Generation_Job の状態が succeeded か failed かを問わず数に含める。【要確認】
6. IF 生成、校正、または再生成のリクエストを HTTP ステータス 429 で拒否した場合、THEN THE Message_API SHALL そのリクエストの Idempotency_Key を保持せず、同じ Idempotency_Key で後から送信されたリクエストを初めて受信したリクエストとして処理する。
7. WHILE ある API_Client のリクエストが 1 秒あたりの上限または 1 日あたりの上限によって HTTP ステータス 429 で拒否されている間、THE Message_API SHALL ほかの API_Client のリクエストを、それぞれの API_Client に設定された上限だけに基づいて受け付ける。

### Requirement 23: 監視とログ

**User Story:** 運用者として、Rails_App 側からの問い合わせに Job_ID や Correlation_ID で答え、障害に早く気づくために、Message_API の稼働状況と障害を把握したい。

#### Acceptance Criteria

1. WHEN Message_API が、認証または入力の検証に失敗したものを含め、ヘルスチェック以外の API リクエストに応答したとき、THE Message_API SHALL そのリクエストについて 1 件の構造化ログを記録し、受信日時、操作の種類（Introduction の API リソースの一覧に挙げた操作のどれか）、認証に成功した場合の API_Client の識別子、リクエストと応答に含まれるすべての Job_ID、リクエストに付いている場合の Correlation_ID、HTTP ステータス、エラー応答の場合のエラーコード、受信から応答を返すまでのミリ秒単位の処理時間を含める。
2. THE Message_API SHALL 認証に失敗したリクエストのログを含め、Message_API が出力するすべてのログに、API_Client の認証情報と署名用シークレットの値を、全体も一部も記録しない。
3. THE Message_API SHALL 入力の検証に失敗したリクエストのログを含め、構造化ログとアプリケーションログのどちらにも、Event_Info、Bullet_Points、Draft_Message、Reference_Message、自由記述のスタイル指示、追加指示、Candidate の本文の値を記録しない。
4. THE Message_API SHALL ヘルスチェック以外のリクエストについて、API_Client ごとと Message_API 全体の両方で、1 分ごとに、リクエスト数、処理時間の 50 パーセンタイルと 95 パーセンタイル、HTTP 4xx の応答の割合、HTTP 5xx の応答の割合、生成モデルの呼び出し回数、生成モデルへの入力と出力に分けたトークンの使用量をメトリクスとして記録する。
5. WHERE 運用者への通知が有効な場合（初版では作らない。Introduction の「初版に含まないもの」を参照）、IF 1 分ごとに集計した直近 5 分間で、ヘルスチェック以外のリクエストへの応答に占める HTTP 5xx の応答の割合が 5% を超えた場合、THEN THE Message_API SHALL その 5 分間の終わりから 5 分以内に、運用者があらかじめ設定した通知先へ、HTTP 5xx の応答の割合と、対象の 5 分間の開始日時と終了日時を含む通知を送る。
6. THE Message_API SHALL 認証情報なしで呼び出せるヘルスチェックを提供し、ヘルスチェックの処理では生成モデルを呼び出さず、ヘルスチェックの応答に API_Client の情報、Owner_ID、保存データ、設定の値を含めない。
7. THE Message_API SHALL 運用者が、記録から 90 日以内の構造化ログを、Job_ID または Correlation_ID を指定して検索できるようにする。
8. WHILE Message_API が保存データを読み書きできる間、WHEN ヘルスチェックが呼び出されたとき、THE Message_API SHALL 1 秒以内に HTTP ステータス 200 を返す。
9. IF ヘルスチェックが呼び出された時点で Message_API が保存データを読み書きできない場合、THEN THE Message_API SHALL 1 秒以内に HTTP ステータス 503 を返す。

### Requirement 24: AWS 上での稼働と構成の管理

**User Story:** 運用者として、環境ごとの差と、手作業による設定の誤りを減らすために、Message_API 一式を AWS 上に同じ手順で構築・更新したい。

#### Acceptance Criteria

1. THE Message_API SHALL リクエストを処理する実行環境と、Generation_Job、Candidate、Idempotency_Key の保存先を、AWS 上に置く。
2. THE Message_API SHALL 開発、検証、本番の各環境で使うすべての AWS リソースを 1 つの構成の定義にコードで記述し、対象の環境名と環境ごとの設定値だけを変えた同じ手順で、各環境を構築・更新できるようにする。
3. THE Message_API SHALL 認証情報、署名用シークレット、生成モデルなど外部のサービスへの接続に使う秘密情報を、実行時に秘密情報の保管場所から読み込み、これらの値をソースコード、構成の定義、環境ごとの設定値のいずれにも書かない。
4. WHEN 運用者がソースコードを変えずに、環境ごとの設定値にある生成モデルの識別子を変更して環境に適用したとき、THE Message_API SHALL 適用が完了した後に作成する Generation_Job から、変更後の識別子の生成モデルを使う。
5. WHILE 本番環境で AWS の 1 つのアベイラビリティゾーンが停止している間、THE Message_API SHALL 停止の発生から 5 分を過ぎた後に受け付けたリクエストを残りのアベイラビリティゾーンで処理し、停止の前に保存を終えた Generation_Job と Candidate を、Job_ID による取得、Message_History の検索、Candidate の取得で返す。【要確認】
6. IF Message_API の実行環境の起動時に、必要な秘密情報を秘密情報の保管場所から読み込めない場合、THEN THE Message_API SHALL ヘルスチェックを除くリクエストを処理せず、ヘルスチェックで異常を返し、読み込めなかった秘密情報の名前をログに記録する。
7. IF 環境の更新の適用が途中で失敗した場合、または適用の途中で変更後の識別子の生成モデルを呼び出せないと分かった場合、THEN THE Message_API SHALL 対象の環境を適用前の AWS リソースと環境ごとの設定値に戻してリクエストの処理を続け、適用に失敗したことと失敗の原因を運用者に示す。
8. IF アベイラビリティゾーンの停止のために、processing の Generation_Job のうち要件 16 の受け入れ基準 5 で failed にならなかったもの（例: API_Client が接続を切った後も処理が残った Generation_Job、次版以降の Delivery_Mode が callback または pubsub の Generation_Job）が、Sync_Timeout を過ぎても完了しない場合、THEN THE Message_API SHALL Sync_Timeout を過ぎてから 5 分以内に、その Generation_Job を failed とし、エラーコード timeout と retryable=true を記録する。Delivery_Mode が sync の Generation_Job には、本基準より要件 16 の受け入れ基準 5 を優先して適用する。

### Requirement 25: 将来版の Positive_Rating（良かった文面の連絡）

**User Story:** Rails_App の開発者として、将来は End_User が「この生成文、校正文は良かった」と示した Candidate を Message_API に伝えたい。Message_API がその Candidate を手本に使えば、End_User の好みに近い文面が出やすくなるからである。採用・不採用の管理は、将来版でも Rails_App が行う。

#### Acceptance Criteria

1. WHERE Positive_Rating の受け付けが有効な場合、WHEN API_Client が Candidate_ID を指定して Positive_Rating を送信したとき、THE Message_API SHALL その Candidate に Positive_Rating を記録日時とともに記録する。
2. WHERE Positive_Rating の受け付けが有効な場合、WHEN API_Client が、Positive_Rating が記録済みの Candidate に Positive_Rating を再び送信したとき、THE Message_API SHALL エラー応答を返さず、記録を追加せず、最初の記録日時を保つ。
3. WHERE Positive_Rating の受け付けが有効な場合、WHEN API_Client が Candidate_ID を指定して Positive_Rating の取り消しを送信したとき、THE Message_API SHALL その Candidate を Positive_Rating のない状態にする。
4. WHERE Positive_Rating の受け付けが有効な場合、IF 指定された Candidate_ID の Candidate が、存在しない、呼び出し元の API_Client に属さない、要件 13 の受け入れ基準 8 で存在しないものとして扱う、または Owner_ID 単位のデータの削除の対象である場合、THEN THE Message_API SHALL どの場合にも同じエラーコードで HTTP ステータス 404 を返す。
5. WHERE Positive_Rating の受け付けが有効な場合、WHEN API_Client が Reference_Message の自動選択を指定したとき、THE Message_API SHALL 呼び出し元の API_Client、リクエストの Owner_ID、リクエストの Platform のすべてに一致し、Positive_Rating が記録された Candidate を、Positive_Rating の記録日時の新しい順に、3 件と「5 件から指定された Reference_Message の件数を引いた数」の小さいほうを上限として選び、その本文を Reference_Message として使い、要件 13 の受け入れ基準 1 の検査の対象に含める。
6. WHERE Positive_Rating の受け付けが有効な場合、IF 自動選択の条件に合う Candidate が 0 件である場合、THEN THE Message_API SHALL Generation_Job を failed にせず、ほかに指定された Reference_Message だけを使って処理を続け、自動選択で Reference_Message を選べなかったことを示す警告を Result_Envelope に含める。
7. WHERE Positive_Rating の受け付けが有効な場合、THE Message_API SHALL Message_History の検索結果と Candidate の取得の結果に、Positive_Rating の有無と記録日時を含める。

### Requirement 26: Rails_App なしで試すための Verification_Toolkit

**User Story:** Message_API の開発者として、Rails_App を用意しなくても Message_API を動かして確かめたい。生成モデルを呼ぶ処理は検証が難しかった反省から、外部の生成モデルを呼ばずに決まった結果で確かめる手段と、動作の手本になる Ruby のスクリプトを備えたい。Rails_App 側の開発者は、そのスクリプトを呼び出し方の手本として使える。

#### Acceptance Criteria

1. THE Message_API SHALL Message_API と同じリポジトリで、Rails_App を使わずに Message_API を呼び出す Verification_Toolkit を配る。
2. THE Message_API SHALL Verification_Toolkit に、Ruby で書いた Sample_Client を含め、Sample_Client が生成（generate、from_bullets）、校正（proofread）、再生成、Generation_Job の取得、これまでに提示した文章の一覧、Candidate の取得、Owner_ID 単位の削除のそれぞれを呼び出せるようにする。
3. THE Message_API SHALL Sample_Client に、必須の Idempotency_Key と Correlation_ID の採番、認証情報の付与、Result_Envelope とエラー応答の表示を実装し、Rails_Job が行う処理の手本として読めるようにする。
4. WHEN Sample_Client が retryable=true のエラー（HTTP ステータス 429、503、504）を受け取ったとき、THE Sample_Client SHALL 要件 22 の受け入れ基準 3 の Retry-After を尊重して、同じ Idempotency_Key で再試行する例を示す。
5. THE Message_API SHALL Verification_Toolkit に、Mock_Model を使って Message_API を起動する手段を含め、外部の生成モデル（Bedrock）と Content_Policy（Guardrails）を呼ばずに、あらかじめ決めた結果で生成・校正・再生成を動かせるようにする。
6. THE Message_API SHALL Mock_Model で、生成の成功、文字数の上限を超える本文、これまでの案と同じ本文、Content_Policy 違反、生成モデルの一時的な障害のそれぞれを、入力に応じて再現できるようにする。
7. THE Message_API SHALL Verification_Toolkit に、Introduction の API リソースの一覧の各操作について、正常な応答、入力の検証の失敗、冪等な再送、認証の失敗を少なくとも 1 件ずつ含む Test_Scenario を備える。
8. WHEN 運用者または開発者が Verification_Toolkit のテストを実行したとき、THE Verification_Toolkit SHALL 各 Test_Scenario について、実際の応答が期待する HTTP ステータス、Result_Envelope の主な項目、エラーコードと一致するかを判定し、一致しない項目を示す結果を返す。
9. THE Verification_Toolkit SHALL Mock_Model を使う実行では、外部のネットワーク接続と AWS の認証情報を必要とせずに、Test_Scenario を最後まで実行できるようにする。
10. THE Verification_Toolkit SHALL 実際の生成モデルを使う接続先（開発環境など）に対しても、同じ Sample_Client と Test_Scenario を、接続先と認証情報の指定を変えるだけで実行できるようにする。
11. THE Message_API SHALL Verification_Toolkit の使い方（起動の手順、接続先と認証情報の指定、Sample_Client の実行例、Test_Scenario の実行方法）を記した手順書を同じリポジトリに含める。
12. THE Message_API SHALL Verification_Toolkit を継続的インテグレーションで実行できるようにし、Mock_Model を使う Test_Scenario を、外部のネットワーク接続なしで実行して合否を判定できるようにする。

### Requirement 27: 告知の運用に合わせた指定（運用要望 REQ-01〜REQ-09）

**User Story:** Message_API を使う広報アカウントの運用者として、同じイベントについて投稿ごとに目的を変え、公式のハッシュタグと決まった URL の扱いで告知文を作りたい。曜日の誤りや、運用と合わない警告で、案を手で直す手間を減らしたい。

要望の出どころは、API を利用するアプリ（tewaketter）の `docs/mega_api_requirements.md`。項目の追加はすべて任意で、省略したときの動きは変えない（OpenAPI v1 の、項目の追加だけで拡張する方針）。

#### Acceptance Criteria

1. WHERE リクエストに content_instruction（1,000 文字以下）が含まれる場合、THE Message_API SHALL generate と from_bullets で、その内容を「今回の投稿で案内したい内容・目的」として、Event_Info とは独立した項目で生成モデルに渡し、書かれた日付・時刻・URL を要件 12 の照合で不一致にしない候補に加える。proofread で指定されたときは invalid_request にする。（REQ-01）
2. WHERE リクエストに fixed_hashtags（10 件以下）が含まれる場合、THE Message_API SHALL generate と from_bullets で、返すすべての Candidate の本文にそれらを含める。allow_additional_hashtags が false（既定）のときは、それ以外のハッシュタグを本文から除く。固定ハッシュタグの数が Platform のハッシュタグ数の上限を超えるときは invalid_request にする。（REQ-02）
3. WHERE リクエストに reserved_length が含まれる場合、THE Message_API SHALL Platform の文字数の上限から reserved_length を引いた値を、その依頼の生成・校正の上限にする。上限以上の値は invalid_request にする。（REQ-02）
4. WHEN proofread の依頼に style_parameters.hashtag_count と style_preset_id のどちらも含まれないとき、THE Message_API SHALL ハッシュタグの数を 0 に固定せず、下書きのハッシュタグを削除しないよう生成モデルに指示する。fixed_hashtags があるときは、それを残し、allow_additional_hashtags が false なら追加しないよう指示する。（REQ-02）
5. THE Message_API SHALL 生成モデルに渡す開始・終了日時に、日時のタイムゾーンの暦に基づく曜日を添える（出力言語が en のときは英語の曜日）。（REQ-03）
6. WHEN generate または from_bullets の案に、Event_Info と食い違う日付・曜日・時刻の記載があるとき、THE Message_API SHALL その案を要件 7.14 のやり直しの対象にし、修正の指示を添えて再生成する。やり直しても直らなかった案だけを、要件 12 の警告つきで返す。（REQ-03）
7. THE Message_API SHALL 本文の曜日の照合で、日本語と英語（Mon〜Sun、正式名）の曜日を扱い、UTC オフセットを時刻として取り出さない。（REQ-03）
8. WHERE リクエストに include_event_url（required、optional、omit）が含まれる場合、THE Message_API SHALL required（既定）では event_info.url を本文に含めるよう生成モデルに指示して記載漏れを警告し、optional と omit では記載漏れを警告しない。omit では URL を書かないよう指示する。Event_Info にない URL が本文にあるときの不一致の警告は、いずれの値でも付ける。（REQ-04）
9. WHERE event_info に related_urls（ラベル、URL、primary。20 件以下）が含まれる場合、THE Message_API SHALL それらを本文にあっても不一致にしない URL として扱う。記載漏れは、primary の URL があればそれらだけを必須とし、なければ url と related_urls のどれか 1 つが書かれていれば警告しない。（REQ-05）
10. THE Message_API SHALL Consistency_Warning の event_field を OpenAPI の入力項目名（starts_at、ends_at、url、related_urls、追加項目のキー）で示し、同じ内容の配列 event_fields を加え、Warning の message に、本文の該当記述と Event_Info の値（日時は曜日つき）を含める。（REQ-06）
11. WHERE event_info に schedule_tentative が true で含まれる場合、THE Message_API SHALL generate と from_bullets で、日時を断定せず仮であることが伝わる表現にするよう生成モデルに指示する。（REQ-07）
12. THE Message_API SHALL from_bullets の Bullet_Points の反映状況で、本文が項目を表記の違いを除いて含むか、生成モデルが内容を盛り込んだと答えた項目を reflected とする。（REQ-08）
13. WHERE リクエストに project_context（name、description、related_urls、hashtags）が含まれる場合、THE Message_API SHALL generate と from_bullets で、Event_Info とは別の項目として生成モデルに渡し、related_urls を不一致にしない URL に加える。hashtags は参考として渡すだけで、本文には自動では入れない。（REQ-09）
14. WHEN 再生成を依頼されたとき、THE Message_API SHALL 元の Generation_Job の content_instruction、fixed_hashtags、allow_additional_hashtags、reserved_length、include_event_url、project_context を引き継ぐ。（要件 10.3 の拡張）
