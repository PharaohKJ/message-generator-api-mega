# Implementation Plan

## Overview

Python（Lambda）と AWS CDK（Python）で初版を実装するタスクの一覧。design.md のレイヤー構成（ドメイン層＝AWS 非依存の純粋関数、インフラ層＝port）に沿う。プロパティテストは Hypothesis で書き、design の Correctness Properties P1〜P15 と 1 対 1 で対応させる（各テスト最低 100 例）。

初版では作らないもの（Content_Policy の検査の実装＝要件 13、運用者への通知＝要件 23.5、コールバック＝要件 18、Pub/Sub＝要件 19、Positive_Rating＝要件 25、大阪リージョン・スループット拡張）は、port の素通り実装やエラーコードの予約にとどめ、タスクに含めない。

## Tasks

- [x] 1. プロジェクトの土台とスケルトン
  - [x] 1.1 Python プロジェクト（pyproject、pytest、hypothesis、boto3、aws-lambda-powertools）と、domain / app / infra / api / tests / verification / cdk のディレクトリ構成、lint・format を用意する _Requirements: 24.2_
  - [x] 1.2 ドメインの型・列挙・値オブジェクト（Generation_Mode、状態、StyleParameters、Change、EventInfo、Candidate、ResultEnvelope、Error、PlatformProfile）を定義する _Requirements: 2.3, 6.2, 17.3_
  - [x] 1.3 OpenAPI 3 定義のスケルトン（全パス、Result_Envelope、エラー形式、Delivery_Mode、予約するエラーコード）を作る _Requirements: 17.1, 17.3, 17.5, 17.7_

- [x] 2. ドメイン層の純粋関数とプロパティテスト
  - [x] 2.1 文字数の数え方（count_code_points、Platform_Profile による count_text_length、URL は別の数え方）を実装する _Requirements: 7.4, 14.10_
  - [x] 2.2 （プロパティテスト）プロパティ P2「文字数と入力長はコードポイントで数える」を書く _Requirements: 7.4, 14.10_
  - [x] 2.3 Style_Parameters の解決（resolve_style、個別指定＞Preset＞既定の優先順、ハッシュタグ数の上限への丸め）を実装する _Requirements: 6.3, 6.4, 6.5, 6.10, 7.13_
  - [x] 2.4 （プロパティテスト）プロパティ P3「Style_Parameters の解決は優先順と全項目性を満たす」を書く _Requirements: 6.3, 6.4, 6.5, 6.10, 7.13_
  - [x] 2.5 校正の変更一覧の適用（apply_changes）と検証（validate_changes、位置・before 一致・範囲の重なりなし）を実装する _Requirements: 5.3, 5.5, 5.6, 5.9_
  - [x] 2.6 （プロパティテスト）プロパティ P1「校正の変更一覧の適用は校正後の本文に一致する」を書く _Requirements: 5.3, 5.5, 5.6, 5.9_
  - [x] 2.7 日時・URL の抽出と照合（find_consistency_warnings、タイムゾーン・年省略・午前午後・URL の大文字小文字の規則）を実装する _Requirements: 12.2, 12.3, 12.4, 12.5, 12.8, 12.9, 12.10_
  - [x] 2.8 （プロパティテスト）プロパティ P4「日時・URL の照合は定めた規則どおりに判定する」を書く _Requirements: 12.2, 12.3, 12.4, 12.5, 12.8, 12.9_
  - [x] 2.9 これまでの案との重複の判定（is_duplicate、前後の空白を除いた一致）を実装する _Requirements: 11.3, 11.4_
  - [x] 2.10 エラーコード・HTTP ステータス・retryable の対応表と Result_Envelope／エラー応答の組み立てを実装する _Requirements: 14.1, 14.8, 14.9, 10.7, 17.3, 17.10_
  - [x] 2.11 （プロパティテスト）プロパティ P7「エラー応答の共通形式と retryable の対応は一貫する」を書く _Requirements: 14.1, 14.8, 10.7_

- [x] 3. 永続化（DynamoDB リポジトリ）と冪等性
  - [x] 3.1 単一テーブルのキー設計・GSI と JobRepository の DynamoDB 実装（Generation_Job・Candidate の保存と Job_ID／Candidate_ID による取得）を実装する _Requirements: 2.1, 2.5, 2.6, 8.4, 21.1_
  - [x] 3.2 API_Client と Owner_ID の組による区分、論理削除（deleted_at）と存在しない扱いを実装する _Requirements: 1.5, 1.6, 2.7, 8.11, 13.8, 21.7_
  - [x] 3.3 （プロパティテスト）プロパティ P9「Owner・API_Client による区分は保たれる」を書く _Requirements: 1.5, 1.6, 1.11, 8.1, 8.12, 11.2, 21.1_
  - [x] 3.4 （プロパティテスト）プロパティ P10「論理削除後の Candidate と Job はどの操作からも見えない」を書く _Requirements: 13.8, 21.7_
  - [x] 3.5 Message_History の検索（新しい順・安定な並び、Platform／Event_Ref／作成日時／キーワードの絞り込み、署名付きカーソルのページング）を実装する _Requirements: 8.1, 8.2, 8.3, 8.5, 8.6, 8.7, 8.8, 8.9, 8.10_
  - [x] 3.6 （プロパティテスト）プロパティ P8「検索は並び・フィルタ・被覆を満たす」を書く _Requirements: 8.5, 8.8, 8.10_
  - [x] 3.7 冪等性の制御（IdempotencyStore、条件付き書き込みでの再送判定、24 時間保持、衝突・202・新しい試行）を実装する _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.7, 15.9, 15.10, 15.11_
  - [x] 3.8 （プロパティテスト）プロパティ P5「冪等性 — 同じ鍵と本文の再送は結果を変えない」を書く _Requirements: 15.3, 15.4, 15.5, 15.7_
  - [x] 3.9 DynamoDB Local／moto を使ったリポジトリと冪等性の結合テストを書く _Requirements: 15.8, 24.1_

- [x] 4. Generation_Job の状態機械とジョブ生成
  - [x] 4.1 状態機械（queued→processing→succeeded／failed、queued→failed のみ許す）と一意の Job_ID 発行を実装する _Requirements: 2.1, 2.3, 2.4, 2.10, 2.11, 2.12_
  - [x] 4.2 （プロパティテスト）プロパティ P6「状態遷移は許された向きだけに起きる」を書く _Requirements: 2.3, 2.4_
  - [x] 4.3 Correlation_ID・使用した生成モデルの識別子・テンプレート版・親 Job_ID の記録を実装する _Requirements: 2.8, 2.9, 10.2_

- [x] 5. 生成・校正・再生成のユースケース
  - [x] 5.1 ポート（GenerationModel、ContentPolicy）と、初版用の素通り ContentPolicy・Mock_Model（成功／文字数超過／既出と同じ本文／一時障害）を実装する _Requirements: 13.6, 14.5, 24.4, 26.5, 26.6_
  - [x] 5.2 generate／from_bullets の後処理（文字数・ハッシュタグの調整、重複の除外、最大 2 回のやり直し、不足の警告、件数の整合、反映状況）を実装する _Requirements: 3.1, 3.5, 3.6, 3.7, 3.8, 4.1, 4.3, 4.4, 4.5, 4.7, 4.8, 6.12, 7.5, 7.8, 7.9, 7.10, 7.14, 11.1, 11.3, 11.4, 11.5, 11.6, 11.8_
  - [x] 5.3 （プロパティテスト）プロパティ P11「返した Candidate と警告の件数の合計は指定した候補数に等しい」を書く _Requirements: 3.5, 3.7, 5.1, 11.5_
  - [x] 5.4 （プロパティテスト）プロパティ P12「返す Candidate は文字数・ハッシュタグ・重複なしの不変条件を満たす」を書く _Requirements: 3.8, 4.3, 6.12, 7.5, 7.8, 11.3_
  - [x] 5.5 proofread のユースケース（Candidate 1 件、変更一覧、Proofread_Level の既定と制限、直す箇所なし、文字数の警告）を実装する _Requirements: 5.1, 5.2, 5.4, 5.7, 5.8, 5.10, 7.6, 7.7, 7.12_
  - [x] 5.6 比較対象の Candidate の選択（親 Job の系列、または同じ Owner と Event_Ref、最大 20 件、除外対象を含めない）を実装する _Requirements: 11.1, 11.2, 11.7, 11.8_
  - [x] 5.7 再生成の入力の引き継ぎと項目の上書き、Message_Type の引き継ぎを実装する _Requirements: 10.1, 10.3, 10.4, 10.9, 20.8_
  - [x] 5.8 （プロパティテスト）プロパティ P13「再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない」を書く _Requirements: 10.1, 10.3, 10.9, 20.8_
  - [x] 5.9 Reference_Message の解決（Candidate_ID／本文の直接指定、件数・長さの検証、使った一覧の記録）と Consistency_Warning の付与を組み込む _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.7, 9.8, 12.1, 12.6, 12.7_

- [x] 6. API 層（ルーティング・入力検証・各エンドポイント）
  - [x] 6.1 Powertools の Event Handler でのルーティングと OpenAPI による入力検証、Message_Type／Platform／Delivery_Mode の受理を実装する _Requirements: 14.2, 14.3, 14.4, 14.6, 14.7, 17.2, 17.8, 20.1, 20.2, 20.3, 20.6, 20.7_
  - [x] 6.2 共通のエラー応答の返却と、API Gateway のゲートウェイレスポンス（401・403・429・400・413 を共通形式にそろえる）を実装する _Requirements: 14.1, 17.3, 17.10_
  - [x] 6.3 生成・校正（POST /v1/generation-jobs、Delivery_Mode=sync、Sync_Timeout、504、接続断でも処理継続）を端から端で実装する _Requirements: 3.2, 3.3, 3.4, 3.9, 3.10, 3.11, 4.2, 4.6, 5.11, 5.12, 6.1, 6.6, 6.7, 6.8, 6.9, 6.11, 6.13, 7.1, 7.2, 7.3, 7.11, 16.1, 16.2, 16.5, 16.6, 16.7, 16.8_
  - [x] 6.4 再生成（POST /v1/generation-jobs/{job_id}/regenerations、404・409・400 の分岐）を実装する _Requirements: 10.5, 10.6, 10.7, 10.8_
  - [x] 6.5 Generation_Job の取得（GET /v1/generation-jobs/{job_id}、状態ごとの Result_Envelope、404）を実装する _Requirements: 2.6, 2.7, 2.10, 2.11, 2.12, 17.4_
  - [x] 6.6 これまでに提示した文章の一覧（GET /v1/candidates）と Candidate の取得（GET /v1/candidates/{candidate_id}）を実装する _Requirements: 8.1, 8.4, 8.7, 8.11, 8.12_
  - [x] 6.7 Platform の一覧（GET /v1/platforms）と Style_Preset の一覧（GET /v1/style-presets）を SSM の設定から返す _Requirements: 6.1, 6.6, 6.9, 7.1, 7.3, 20.4, 20.5_
  - [x] 6.8 Owner 単位の削除（DELETE /v1/owners/{owner_id}、論理削除・受付応答・データなしでも同じ応答）を実装する _Requirements: 21.6, 21.7, 21.9_
  - [x] 6.9 ヘルスチェック（GET /health、認証不要、保存データの可否で 200／503、秘密を含めない）を実装する _Requirements: 23.6, 23.8, 23.9, 24.6_

- [x] 7. 認証・権限（Lambda オーソライザー）
  - [x] 7.1 オーソライザー（Authorization ヘッダのトークン検証、権限の判定、流量キーの返却、約 60 秒のキャッシュ）を実装する _Requirements: 1.1, 1.3, 1.6, 1.9, 22.1_
  - [x] 7.2 401・403、未登録・失効、認証情報の再発行、新規登録時の全操作不許可を実装する _Requirements: 1.2, 1.4, 1.8, 1.10_
  - [x] 7.3 オーソライザーの例・エッジのテスト（認証・権限・流量キー・反映の遅れ）を書く _Requirements: 1.2, 1.4, 1.9, 1.10_

- [x] 8. 流量制限
  - [x] 8.1 1 日あたりの作成数の日次カウンタ（日本時間の暦日、failed も数える、境界で 429・daily_quota_exceeded・リセット日時）を実装する _Requirements: 22.2, 22.4, 22.5_
  - [x] 8.2 （プロパティテスト）プロパティ P14「1 日あたりの作成数は境界で正しく拒否する」を書く _Requirements: 22.4, 22.5_
  - [x] 8.3 API Gateway の Usage Plan（1 秒あたりの流量、流量キー、429 と Retry-After の整形）を CDK で設定する _Requirements: 22.1, 22.3, 22.7_
  - [x] 8.4 429 で拒否したリクエストの Idempotency_Key を保持しない処理を実装する _Requirements: 22.6_

- [x] 9. ログとメトリクス（通知は初版で作らない）
  - [x] 9.1 構造化ログ（Job_ID・Correlation_ID・操作・ステータス・処理時間など）とメトリクス（処理時間・エラー率・モデル呼び出し・トークン）を実装する _Requirements: 23.1, 23.4, 23.7_
  - [x] 9.2 （プロパティテスト）プロパティ P15「ログに秘密と利用者の内容を出さない」を書く _Requirements: 23.2, 23.3_

- [x] 10. 削除ワーカー
  - [x] 10.1 保持期間を過ぎた Generation_Job・Candidate の掃き取りと、Owner 論理削除の物理削除を実装する _Requirements: 21.3, 21.4, 21.5, 21.6, 21.8_
  - [x] 10.2 DynamoDB TTL の併用と、削除の結合テスト（期限切れ・Owner 単位・期限内に終わらないときの継続）を書く _Requirements: 21.5, 21.6, 21.10_

- [x] 11. CDK インフラ
  - [x] 11.1 DynamoDB（単一テーブル・GSI・TTL・KMS 暗号化）を CDK で定義する _Requirements: 21.2, 24.1_
  - [x] 11.2 Lambda（API ハンドラ・オーソライザー・削除ワーカー）と API Gateway リージョン REST API（統合タイムアウトの引き上げ、TLS、オーソライザー付与）を定義する _Requirements: 1.1, 1.7, 16.3, 16.4, 24.1_
  - [x] 11.3 Secrets Manager・SSM Parameter Store（モデル識別子・Platform_Profile・Style_Preset）・KMS を定義する _Requirements: 6.1, 7.11, 20.4, 24.3, 24.4_
  - [x] 11.4 EventBridge Scheduler（削除ワーカーの定期起動）と CloudWatch Logs／Metrics／Logs Insights を定義する _Requirements: 21.5, 23.1, 23.4, 23.7_
  - [x] 11.5 1 つの定義から dev／stg／prod を構築する構成、複数 AZ、秘密情報の外出し、起動時読み込み失敗と適用失敗時のロールバックを実装する _Requirements: 24.2, 24.3, 24.5, 24.6, 24.7, 24.8_
  - [x] 11.6 CDK のアサーションテスト（暗号化・TTL・Usage Plan・統合タイムアウト・マルチ AZ）を書く _Requirements: 21.2, 22.1, 24.2, 24.5_

- [x] 12. Verification Toolkit（Rails なしで試す。要件 26）
  - [x] 12.1 Ruby の Sample_Client（各操作、Idempotency_Key・Correlation_ID の採番、認証、retryable に応じた再試行）を実装する _Requirements: 26.2, 26.3, 26.4_
  - [x] 12.2 Mock_Model での起動手段（SAM Local ＋ DynamoDB Local／moto、環境変数での差し替え、外部接続と AWS 認証情報なし）を用意する _Requirements: 26.5, 26.9, 26.10_
  - [x] 12.3 Test_Scenario（各操作の正常・入力の検証失敗・冪等な再送・認証失敗）を書く _Requirements: 26.7_
  - [x] 12.4 run_scenarios.rb（期待する HTTP ステータス・Result_Envelope の主な項目・エラーコードとの突き合わせと差分の表示）を実装する _Requirements: 26.8_
  - [x] 12.5 手順書（verification/README.md、起動・接続先と認証情報・実行例）を書く _Requirements: 26.1, 26.11_
  - [x] 12.6 CI で Mock_Model の Test_Scenario を外部接続なしで実行する設定を追加する _Requirements: 26.12_

- [x] 13. 契約・スモーク・仕上げ
  - [x] 13.1 OpenAPI 契約テスト（実際のリクエスト検証・レスポンスが定義と一致、同一メジャー内は追加のみ）を書く _Requirements: 17.6, 17.7, 17.9_
  - [x] 13.2 実 Bedrock に対するスモークテスト（イベント名を含む・スタイル反映などを少数で確認。AWS 認証情報がある環境でだけ実行し、無ければ skip 理由を明示） _Requirements: 3.1, 3.11, 6.7_
  - [x] 13.3 end-to-end のチェックポイント（Verification Toolkit が CI で緑になり、初版の全操作が Mock_Model で通ることを確認） _Requirements: 26.8, 26.12_

- [x] 14. 本番の生成モデルと未実装の洗い出し（1st version コミット後に追加）
  - [x] 14.1 実装の洗い出し（`NotImplementedError`・501・TODO・未接続のポートを全て列挙し、初版の範囲内の欠落を一覧にして直す） _Requirements: 3.1, 24.4_
  - [x] 14.2 `BedrockGenerationModel` を実装する（Converse API、東京リージョンのオンデマンド、プロンプト組み立て、トークン数の取得、スロットリング・タイムアウト・一時障害の retryable への対応づけ、モデル ID の設定参照）。boto3 の Stubber／moto を使った単体テストを書く _Requirements: 3.1, 3.11, 6.7, 14.5, 24.4_
  - [x] 14.3 Lambda 実行ロールの IAM（bedrock:InvokeModel／Converse の最小権限）と CDK のアサーションテストを確認・追加する _Requirements: 24.4_
  - [x] 14.4 Ruby のローカルテストの総合確認（Sample_Client の全操作、run_scenarios.rb の全シナリオを、ローカル起動した Message_API に対して実行し、結果を記録する。Docker が使えれば SAM Local でも実行する） _Requirements: 26.1, 26.8, 26.9, 26.10_
  - [x] 14.5 14 章のチェックポイント（ruff・mypy・pytest・cdk テスト・Ruby テスト・全シナリオが緑。13.2 は認証情報があれば実行） _Requirements: 26.12_
  - [x] 14.6 SAM Local 経由の実行で認証失敗シナリオ 11 件が失敗する問題を解消する（SAM Local は CDK の GatewayResponse を適用せず、未登録トークンで 502 を返す）。シナリオに「ゲートウェイ依存」の印を付け、run_scenarios.rb で SAM Local 実行時に除外できるようにし、手順書に理由を書く。除外した挙動は CDK のアサーションテストと local_gateway 経由の実行で担保する _Requirements: 26.9, 26.10_
  - [x] 14.7 Rails_Job が API を使う手順をそのまま読める、短く単純な Ruby のサンプル（verification/examples/）を書く。ユーザーストーリーごとに 1 ファイル（標準ライブラリだけ、各ファイル 60 行前後まで、ループ・クラス・設定の読み込みを避け上から下へ読める形）。実際にローカルで動かして確認し、手順書から案内する。既存の Sample_Client と run_scenarios.rb は残す _Requirements: 26.2, 26.3, 26.4_
  - [x] 14.8 デプロイ済みの dev 環境（実 API Gateway・Lambda・DynamoDB・Bedrock）に対して、テスト用 API_Client を登録し、Ruby の run_scenarios.rb と examples を実行して動作を確認する。実モデルで成立しないシナリオを分類して記録し、結果を手順書に残す _Requirements: 26.8, 26.11_
  - [x] 14.9 API を使うだけの Ruby プログラマ向けのチュートリアル（リポジトリ直下の TUTORIAL.html）を書く。1 つのシナリオを段階的に進め、全機能を実際のサンプルコードで使ってみせる。掲載コードはすべて実際に動かして確認する _Requirements: 26.1, 26.11_
  - [x] 14.10 提供者向けの運用手順書（リポジトリ直下の OPERATION.md）を書く。あわせて、手作業だった「API キーの作成と Usage Plan への関連付け」を manage_clients.py に取り込む（登録時に自動で行い、冪等にする） _Requirements: 1.3, 1.8, 21.8, 22.1, 22.2, 24.2_
  - [x] 14.11 manage_clients.py が、利用者に伝える接続先 URL を表示するようにする（register、reissue、新しい endpoint サブコマンド）。あわせて OPERATION.md を「構築編」と「運用編」に分け、運用編だけで URL を取得して利用者に渡せるようにする _Requirements: 1.3, 24.2_

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "11.1"] },
    { "id": 2, "tasks": ["2.1", "2.3", "2.5", "2.7", "2.9", "2.10", "3.1", "4.1", "5.1", "6.1", "7.1", "11.2", "11.3", "11.4", "12.1"] },
    { "id": 3, "tasks": ["2.2", "2.4", "2.6", "2.8", "2.11", "3.2", "3.5", "3.7", "4.2", "4.3", "5.2", "5.5", "5.7", "6.2", "6.5", "6.7", "6.9", "7.2", "8.1", "8.3", "9.1", "11.5", "12.3"] },
    { "id": 4, "tasks": ["3.3", "3.4", "3.6", "3.8", "3.9", "5.3", "5.4", "5.6", "5.8", "5.9", "6.6", "6.8", "7.3", "8.2", "8.4", "9.2", "10.1", "11.6", "12.4"] },
    { "id": 5, "tasks": ["6.3", "10.2"] },
    { "id": 6, "tasks": ["6.4", "12.2", "13.1"] },
    { "id": 7, "tasks": ["12.5", "12.6", "13.2"] },
    { "id": 8, "tasks": ["13.3", "14.1"] },
    { "id": 9, "tasks": ["14.2", "14.3"] },
    { "id": 10, "tasks": ["13.2", "14.4"] },
    { "id": 11, "tasks": ["14.5"] },
    { "id": 12, "tasks": ["14.6"] },
    { "id": 13, "tasks": ["14.7"] },
    { "id": 14, "tasks": ["14.8"] },
    { "id": 15, "tasks": ["14.9"] },
    { "id": 16, "tasks": ["14.10"] },
    { "id": 17, "tasks": ["14.11"] }
  ]
}
```

## Notes

- プロパティテスト（2.2、2.4、2.6、2.8、2.11、3.3、3.4、3.6、3.8、4.2、5.3、5.4、5.8、8.2、9.2）は、design の Correctness Properties P1〜P15 と 1 対 1 で対応する。実装のタスクの直後に置き、Hypothesis で最低 100 例を試す。
- 偽の生成モデル（Mock_Model）を使うタスク（5.2〜5.5 の後処理のプロパティ、Verification Toolkit）は、外部の生成モデルを呼ばずに後処理の不変条件を確かめる。文章の質に依存する確認は、13.2（実 Bedrock のスモーク）に限る。本番の `BedrockGenerationModel` は 14.2 で実装する。
- Content_Policy（要件 13）は初版では `ContentPolicy` port の素通り実装（5.1）にとどめ、エラーコードは OpenAPI に予約する（1.3）。運用者への通知（要件 23.5）は作らず、ログとメトリクス（9.1）までとする。
- タスクの並列実行は依存グラフの wave に従う。ある wave のタスクはすべて、より小さい番号の wave のタスクだけに依存する。
