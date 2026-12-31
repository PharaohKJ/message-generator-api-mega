# Implementation Plan
## Overview
旧構造（呼び出しごとに `event_info` などを送る形）を、プロジェクト・イベント中心の構造に作り替えるタスクの一覧。design.md のレイヤー構成（domain＝AWS 非依存の純粋関数、app＝ユースケース、infra＝DynamoDB・Bedrock、api＝ルーティング）に沿う。旧版との互換と旧データの引き継ぎは考えない。
旧版のタスク（1〜14 章。すべて完了済み）は、この構造への作り替えで置き換えるため、一覧から外した。履歴は git のログに残っている。
タスクはコミットの単位に分けてある。番号の順に進める。各章の終わりに、章ごとの確認コマンドを実行する。
プロパティテストは Hypothesis で書き、design の Correctness Properties P1〜P20 と 1 対 1 で対応させる（各テスト最低 100 例）。
作らないもの: Content_Policy の検査の実装、運用者への通知、コールバックと Pub/Sub、Positive_Rating、stg と prod への適用、dev へのデプロイ（デプロイは、旧項目の削除を伴うので、利用者の確認を取って別に行う）。
## Tasks
- [x] 1. ドメイン層の追加（旧コードはまだ消さない。追加だけで、既存のテストは通ったまま）
  - [x] 1.1 Project・Event・InfoItem・Document・Target・Scope・ContextSources の型と、件数の上限などの定数（`domain/models.py`）、新しいエラーコード `resource_limit_exceeded`・`concurrent_update` と HTTP ステータスの対応（`domain/errors.py`、`domain/enums.py`）を足す _Requirements: 2.1, 4.4, 16.1_
  - [x] 1.2 Tag の正規化と検証（`domain/tags.py`。前後の空白除去、先頭の `#` 除去、NFKC、小文字化、`#` の禁止、20 個までの重複除去）を実装する _Requirements: 6.1, 6.2_
  - [x] 1.3 （プロパティテスト）プロパティ P16「Tag の正規化は冪等で、検索はモデルの集合の積と一致する」の正規化の部分を書く（検索の部分は 2.4 で足す） _Requirements: 6.1, 6.2_
  - [x] 1.4 Context の組み立て（`domain/context.py`。12,000 文字の予算、Event の Info → Project の Info → Event の Document → Project の Document の順、先頭から連続して入れる、Document は 4,000 文字まで・残り 300 文字以上のときだけ切り詰め、`omitted` の記録）を実装する _Requirements: 8.4, 8.5_
  - [x] 1.5 （プロパティテスト）プロパティ P17「Context の組み立ては予算と優先順を守る」を書く _Requirements: 8.4, 8.5_
  - [x] 1.6 曜日の注記（`annotate_iso_value`。Event の日時と、ISO 8601 の日付・日時だけの Info の値）を実装する _Requirements: 8.6_
  - [x] 1.7 （プロパティテスト）プロパティ P18「曜日の注記は暦と一致し、ISO 以外の値は変えない」を書く _Requirements: 8.6_
  - [x] 1.8 確認: `pytest tests/unit tests/contract tests/integration` が通る。節目として、P16〜P18 を `pytest tests/property/test_property_16* tests/property/test_property_17* tests/property/test_property_18*` で実行する
- [x] 2. キー設計と ProjectRepository（infra。追加だけ）
  - [x] 2.1 `infra/keys.py` に、新しいキー（`PROJECT#`、`PD#<pid>#...`、`TAGP#`、`TAGE#`、新しい Job・Candidate の SK、GSI2 のキー）の組み立てを足す _Requirements: 1.4, 6.3_
  - [x] 2.2 `app/ports.py` に `ProjectRepository`、`Scope`、`Target`、`Page` を足す _Requirements: 2.1_
  - [x] 2.3 `infra/project_repository.py` を実装する（Project・Event の作成・取得・更新・削除、`version` による楽観ロックと 3 回のやり直し、作成時の Tag と Info の同時登録のトランザクション、Info の upsert、Document の CRUD、件数の上限、論理削除、`load_context_sources`、`mark_owner_deleted`） _Requirements: 2.1〜2.7, 3.1〜3.7, 4.1〜4.7, 5.1〜5.7, 7.1〜7.6_
  - [x] 2.4 Tag の検索（`TAGP#`・`TAGE#` の索引、最初の Tag を Query して残りを `contains` で AND、`BatchGetItem` で根を読み、削除済みを除く、最大 5 回の Query で打ち切ってカーソルを返す）と、署名付きカーソルのページングを実装する _Requirements: 6.3〜6.7, 2.6, 2.7_
  - [x] 2.5 moto での結合テスト（`tests/integration/test_project_repository*.py`。トランザクションの条件、`version` の競合、Tag の索引と AND 検索、論理削除の見え方、件数の上限、ページング、別の (API_Client, Owner) から届かないこと）を書く _Requirements: 1.4, 1.5, 2.1〜7.6_
  - [x] 2.6 （プロパティテスト）P16 の検索の部分、P19「Info の登録は冪等で、一覧は key の昇順」、P20「カーソルのページングは重複も漏れもない」を書く _Requirements: 4.1, 4.5, 6.3, 2.6_
  - [x] 2.7 確認: `pytest tests/unit tests/contract tests/integration`。節目として P16・P19・P20 のプロパティテストを実行する
- [x] 3. リソース（Project・Event・Info・Document・Tag）の API
  - [x] 3.1 app 層のユースケース（`app/projects.py`、`app/events.py`、`app/info.py`、`app/documents.py`、`app/tag_search.py`）を実装する _Requirements: 2〜7_
  - [x] 3.2 入力の検証（`api/validation_resources.py`。本文の項目、`owner_id`、`limit`・`cursor`、Info の key、未知の項目の拒否）を実装し、`api/validation.py` の共通部分を整理する _Requirements: 1.3, 16.1〜16.4_
  - [x] 3.3 `api/app.py` を `api/routes/`（`catalog.py`、`projects.py`、`events.py`、`info.py`、`documents.py`、`owners.py` と `route_support.py`）に分け、Dispatcher と UseCaseDispatcher、bootstrap に新しい操作を足す。`{key}` は `unquote` を 1 回かける _Requirements: 4.2, 16.1_
  - [x] 3.4 `domain/api_client.py` の `ROUTES` と `ALL_OPERATIONS` に、リソースの操作（`projects:*`、`events:*`、`info:*`、`documents:*`）を足す（旧操作はまだ残す）_Requirements: 1.1, 1.2_
  - [x] 3.5 ユニットテスト（ルーティング、`{key}` のエンコードあり・なし、検証、認可の対応）を書く _Requirements: 4.2, 1.1〜1.3_
  - [x] 3.6 確認: `pytest tests/unit tests/contract tests/integration`
- [x] 4. 生成の作り直し（プロンプト側の部品）
  - [x] 4.1 整合性の照合（`domain/consistency.py`）を、根拠を `ReferenceText`（Event の日時、入力、Context）にして作り直す。記載漏れの警告を廃止し、不一致の警告だけを残す _Requirements: 14.1〜14.4_
  - [x] 4.2 （プロパティテスト）P4 を新しい根拠に合わせて書き直す _Requirements: 14.1〜14.4_
  - [x] 4.3 system プロンプトの組み立て（`infra/bedrock_model.py`。制約と規則、XML 風のタグで背景資料、値のエスケープ、今日の日付、Instruction・要点・下書き・参考文はユーザーメッセージ）と、Mock_Model（Context の件数と切り詰めの有無を本文に付ける）を作り直す _Requirements: 8.3, 8.4, 20.3_
  - [x] 4.4 ユニットテスト（プロンプトのエスケープ、順序、省略の行、Bedrock の Stubber、Mock_Model）を書き直す _Requirements: 8.3, 8.4, 20.3_
  - [x] 4.5 確認: `pytest tests/unit tests/contract tests/integration`（旧い生成のテストは、まだ旧コードに対して通る）
- [x] 5. 生成・校正・再生成・履歴の作り直し（旧コードを置き換える）
  - [x] 5.1 `infra/job_repository.py` を Project 配下のキーに作り直す（`put_job`、`put_candidates`、`get_job`、`get_candidate`、GSI1 の取得と `PK`・`project_id` の確認、GSI2 による比較対象、Project 単位の履歴検索）。`mark_owner_deleted` と `mark_candidates_hidden` を `ProjectRepository` へ移す _Requirements: 13.1〜13.5, 12.1_
  - [x] 5.2 生成のユースケース（`app/context_loader.py`、`app/job_creation.py`、`app/generation.py`、`app/proofreading.py`、`app/regeneration.py`、`app/comparison.py`、`app/references.py`、`app/candidate_query.py`、`app/owner_deletion.py`）を、`instruction`・`event_id`・`max_length` を中心に作り直す。`Idempotency-Key` は任意にし、ないときは `IdempotencyStore` を呼ばない。`context` と `context_truncated` を応答に入れる _Requirements: 8〜15_
    - Owner の削除の「Lambda の残り時間が 5 秒を切ったら止めて 503 `service_unavailable`（retryable=true）」は、最終レビューの指摘への対応で足した（ルートが Lambda の残り時間を `remaining_time_ms` で渡し、`mark_owner_deleted` が 100 件ごとのトランザクションの前に `should_stop` で確かめる）。取り消されたトランザクションのやり直しと、競合が続いたときの 503 も同時に足した
  - [x] 5.3 生成・校正・再生成・Job と Candidate の取得の入力検証と、`api/routes/generation.py` を実装する。廃止した項目（`event_info`、`project_context`、`fixed_hashtags`、`allow_additional_hashtags`、`reserved_length`、`include_event_url`、`content_instruction`、`style_instruction`、`schedule_tentative`、`related_urls`、`generation_mode`、`message_type`、`delivery_mode`）は 400 にする _Requirements: 8.1, 9.1〜9.5, 16.1_
  - [x] 5.4 `domain/api_client.py` の `ROUTES` を 37 の操作に確定し（旧操作を除く）、オーソライザーのポリシーの大きさ（許可・拒否とも 6 KB 以下）を確かめるテストを書く _Requirements: 1.1, 1.2, 19.2_
    - design との違い: design は「許可と拒否のリソースをそれぞれ 1 つのステートメントにまとめる」としているが、IAM の `*` が `/` をまたぐため、Deny `GET /v1/projects/*` が Event、Info、Document の経路にも一致し、一部の権限だけを持つ API_Client が配下の操作を 403 にされる。そこで `api/authorizer.py` の `build_policy` は、`methodArn` から呼ばれた経路を 1 つ求めて Allow か Deny のステートメントを 1 つだけ返す形にし、CDK のオーソライザーの `IdentitySource` に `context.httpMethod` と `context.resourcePath` を足した（キャッシュを経路ごとにする）。`context.resourcePath` を `IdentitySource` に使えるかは AWS 上で確かめていない（dev へのデプロイのときに確かめる）。キャッシュのキーが経路ごとに分かれないと、上位の経路の Allow が配下の経路に一致するので、最終レビューの指摘への対応で、API 層（`route_support.observed`）も context の `allowed_operations` にない操作を 403 にするようにした。design.md の「操作の一覧」の説明も、この方式に直した
    - 3 回目の最終レビューの後、利用者の判断で、操作ごとの許可そのものをやめた（下の Notes）。オーソライザーは、認証できた API_Client にステージのすべての経路を許可し、`IdentitySource` は Authorization ヘッダだけに戻した。上の経路ごとのポリシー、`context.resourcePath`、API 層の `allowed_operations` の判定は、すべて削除した
  - [x] 5.5 削除ワーカーと古い Job の回収（`workers/deletion_worker.py`、`workers/stale_job_reaper.py`）を新しい SK の形に直す。Project と Event の根の `deleted_at` を見て配下を消し、根を最後に消す _Requirements: 7.1〜7.6, 17.1, 17.2_
  - [x] 5.6 旧機能のテスト（固定ハッシュタグ、`include_event_url`、`related_urls`、`project_context`、`content_instruction`、`schedule_tentative`、`event_info`）を削除し、残る機能のテスト（`tests/unit`、`tests/integration`、`tests/property`、`tests/smoke`）を新しい入出力に書き直す。P5、P8〜P13、P15 を新しい形に合わせ、ログに出さない値（Instruction、Info の value、Document、名前）を P15 に加える _Requirements: 8〜15, 18.2_
  - [x] 5.7 観測の操作名（`observability`）を `ROUTES` の操作名に合わせる _Requirements: 18.1_
  - [x] 5.8 確認: `pytest tests/unit tests/integration`、`ruff check .`、`ruff format --check .`、`mypy src`。節目として `pytest tests/property`（約 10 分）を実行する。tests/contract と `test_openapi_definition.py` は 6 章で作り直すので、この章の確認では除く
- [x] 6. OpenAPI の定義と契約テスト
  - [x] 6.1 `openapi/message-api-v1.yaml` を新しい構造に書き直し、`info.version` を `2.0.0` に上げ、`info.description` に、パスの `/v1` は URL の世代であることを書く。操作 37 と `/health`、`owner_id`、`Idempotency-Key`、`Context`、`ErrorCode`（`resource_limit_exceeded`、`concurrent_update`）、`WarningKind`（`context_truncated`）を含める _Requirements: 21.1_
  - [x] 6.2 `tests/contract/snapshots/message-api-v1.baseline.yaml` を、新しい定義の写しに置き換える _Requirements: 21.3_
  - [x] 6.3 `tests/contract/test_openapi_contract.py` と `openapi_support.py` を、新しい操作の実際のリクエスト・レスポンスで定義と照らす形に書き直す。`tests/unit/test_openapi_definition.py` を新しい定義に合わせ、`ROUTES` と OpenAPI の `paths` が一致することを確かめる _Requirements: 21.1〜21.3_
  - [x] 6.4 確認: `pytest tests/unit tests/contract tests/integration`
- [x] 7. CDK
  - [x] 7.1 `cdk/stacks/compute_stack.py` の `OPERATIONS` を 37 + `/health` に直し、リソースの木を `{project_id}`、`{event_id}`、`{key}`、`{document_id}`、`{job_id}`、`{candidate_id}`、`{owner_id}` で作る。すべての `/v1` 操作にオーソライザーを必須にする _Requirements: 19.1, 19.2_
  - [x] 7.2 `cdk/stacks/data_stack.py` のキー設計のコメントを新しい設計に合わせる（テーブルの定義は変えない） _Requirements: 19.1_
  - [x] 7.3 `cdk/scripts/purge_legacy_items.py` を新規に作る（SK が `JOB#` または `CAND#` で始まる項目だけを削除。`PROFILE`、`QUOTA#`、`IDEM` は残す。`--dry-run`、`--env dev` 以外は拒否）。moto でテストする _Requirements: 19.3_
  - [x] 7.4 `cdk/tests` の期待値（ルート、IAM、スナップショット）を直し、OpenAPI の `paths` と `OPERATIONS` が一致することを確かめるテストを足す _Requirements: 19.1, 19.2_
  - [x] 7.5 確認: `cd cdk && python -m pytest tests`（cdk のテストは、リポジトリ直下の `pytest` には含まれない）
- [x] 8. Verification_Toolkit
  - [x] 8.1 `verification/sample_client/message_api_client.rb` を全操作のメソッドに作り直す（`owner_id` は設定で 1 回、key と Tag は URL エンコード）。`check_all_operations.rb`、`example.rb`、`test/message_api_client_test.rb` も合わせる _Requirements: 20.2_
  - [x] 8.2 `verification/scenarios/` を `01_health`〜`13_auth` に作り直し（design の構成）、`run_scenarios.rb` を `Idempotency-Key` ヘッダの指定に対応させる。`SCHEMA.md`、`README.md`、`tests/unit/test_scenarios_static.py` を合わせる _Requirements: 20.1_
  - [x] 8.3 `verification/examples/` を新しい API の使い方（Project を作る、Info を登録する、生成する、再生成する、履歴を見る、削除する）に書き直し、`verification/README.md`、`verification/local/` の説明を合わせる _Requirements: 20.2_
  - [x] 8.4 確認: `ruby verification/test/run_scenarios_test.rb`、`ruby verification/sample_client/test/message_api_client_test.rb`、`.github/workflows/` の CI と同じ手順（`verification/local/start_local.sh --no-sam` で Mock_Model の API を立てて `run_scenarios.rb` を実行）で全シナリオが通る _Requirements: 20.1_
- [x] 9. ドキュメント
  - [x] 9.1 `TUTORIAL.html` を新しい構造（Project、Event、Info、Document、Tag、生成、再生成、履歴、削除）で書き直す。掲載コードは、Mock_Model のローカル API で実際に動かして確かめる _Requirements: 20.2_
  - [x] 9.2 `OPERATION.md` を新しい構造に合わせる（操作ごとの権限 `projects`・`events`・`info`・`documents`、`purge_legacy_items.py` を含む dev のデプロイ順序、削除の仕組み） _Requirements: 19.3, 1.2_
    - 操作ごとの権限の節は、3 回目の最終レビューの後に「使える操作と、API_Client の間の分離」に置き換えた（操作ごとの許可をやめたため）
  - [x] 9.3 `README.md`、`cdk/README.md` を新しい構造に合わせ、`docs/usecases.md` を、新しいユースケース（プロジェクトの準備を少なくして生成する）とパラメータの対応に書き直す _Requirements: 20.2_
  - [x] 9.4 この `tasks.md` のチェックを、実際に終えたものに合わせて更新する
- [x] 10. 最終確認
  - [x] 10.1 `ruff check .`、`ruff format --check .`、`mypy src`、`pytest`（全体で約 17 分）、`cd cdk && python -m pytest tests`、Ruby のテスト 2 本、Mock_Model の Test_Scenario がすべて緑であることを確かめる _Requirements: 20.1, 21.2_
## Notes
- 作業中は、`pytest tests/unit tests/contract tests/integration`（約 40 秒）を使う。プロパティテスト（`tests/property`）は約 10 分かかり、全体の `pytest` は約 17 分かかる。プロパティテストは、章の節目（1、2、5 章の終わり）と最終確認で実行する。章の途中では、触ったプロパティのファイルだけを `pytest tests/property/<ファイル>` で回す。手元で短くするときは `HYPOTHESIS_PROFILE=quick`（100 例）を使い、最終確認は既定の ci（200 例）で行う。
- 1〜5 章の途中では、`tests/contract` と `tests/unit/test_openapi_definition.py` が、新しい操作を知らない旧い定義を見ている。5 章の確認では、この 2 つを除いて確かめ、6 章で作り直す。
- Design の「旧版のテストの扱い」に従い、削除した機能のテストは消し、残る機能のテストは新しい入出力に書き直す。テストの数を減らすために、残る機能のテストを消してはならない。
- `tasks.meta.json` は、旧版のタスクの実行履歴で、この一覧のタスクとは対応しない。
- dev へのデプロイと、dev の旧項目の削除は、この一覧に含めない。利用者の確認を取って、別に行う（design の CDK の章の順序）。
- 例の数: P5 と P14 のストアを通すテスト（50 例と 30 例）、P9（25 例）、P10（15 例）は、moto の往復が重いので、ファイルの中で例の数を個別に指定している（理由は各ファイルに書いてある）。これらは、Overview と design の「100 例以上」を満たさない。P5 と P14 は旧版と同じ数で、P9 と P10 は旧版の 50 例から減らした。
- 3.3 の bootstrap は変えていない（起動時の読み込みだけで、操作名に依存しないため）。`ProjectRepository` は `handler.build_dispatcher` で `UseCaseDispatcher` に渡す。
- 5 章（5.1〜5.7）は 1 つのコミットにした。旧 API を消すと旧 `job_creation` が壊れ、2 つに分けると各コミットでテストが緑にならないため。
- 最終レビュー（`final-review.md`）の指摘への対応: DynamoDB の `TransactionConflict` を待ってやり直し、続けば 409 `concurrent_update` にした。スロットリングなどの一時的な障害は 503 `service_unavailable` にした。Owner の削除は、取り消された 100 件をやり直し、終わらなければ 503 にした。整合性の照合の根拠に、今日の日付を加えた（ほかに日付の根拠があるときだけ）。OpenAPI は、DELETE の 409 などを足して 2.1.0 にした。moto は競合とスロットリングを再現しないので、`tests/integration/test_project_repository_failures.py` で、DynamoDB と同じ形の例外を送出する包みを使って確かめる。
- 2 回目の最終レビューの指摘への対応: ProjectRepository の Query と BatchGetItem をすべて強い整合性（`ConsistentRead=True`）にした。登録した直後の Info と Document が生成の背景資料に入り、直後の一覧、Tag 検索、Owner の削除にも反映される。moto は結果整合でも最新の値を返すので、`tests/integration/test_project_repository_consistency.py` で、`ConsistentRead` が渡ることを確かめる。Info の key に使える文字を、Powertools のルートに一致する文字（`\w`、半角の空白、一部の半角の記号）に限り、使えない文字は、作成時の `info` でも、パス（復号済みでもエンコードしたままでも）でも 400 `invalid_request` にした。OpenAPI の 2.1.0 は公開していないので、版は変えていない。既出の案（直近 50 件）が Context_Budget の外にある点は、利用者の判断でそのままにした（docs/usecases.md の既知の限界）。
- 3 回目の最終レビューの指摘への対応（利用者の判断は `.agents/tasks/restructure-projects/user-decisions-pass4.md`）: Info の key に使える文字を、文字、数字、`_`、半角の `-` と `~` だけにした（`.` と `..` の key が、パスの正規化で親の Project や Event の操作として届くため。ほかの予約文字と半角の空白も除いた）。出力言語で変わる文字列（曜日の表記）を `domain/i18n.py` にまとめ、system プロンプトの今日の日付、背景資料の Event の日時と Info の注記、整合性の警告の根拠の値で同じ表記を使うようにした（en は `(Sat)`）。認可を作り直し、操作ごとの許可（`allowed_operations`、`grant`、`revoke-operations`、`TOKEN_NO_PERMISSION`）をやめた。「API_Client A が作ったリソースを B は読めない・書けない・削除できない」ことは、データのキーで守り、37 の操作のすべてについて、結合テストと Test_Scenario（`13_auth.yaml`）で確かめる。TUTORIAL の付録 D の旧パスは 404 と書いた。削除スクリプトの `--table-name` は、利用者の判断でそのままにした。OpenAPI は公開していないので、版は 2.1.0 のまま（説明と基準のスナップショットだけを直した）。
