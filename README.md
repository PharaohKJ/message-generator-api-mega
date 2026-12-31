# message-generator-api
プロジェクトとイベントに登録した情報から、シェア用の文章（初版は SNS の投稿文）を生成・校正する API（Message_API）。生成には Amazon Bedrock を使う。仕様は `.kiro/specs/message-generator-api/` にある。API の定義は [openapi/message-api-v1.yaml](openapi/message-api-v1.yaml)（`info.version` は 2.1.0）。
## 何ができるか
- Project（企画やシリーズ）と、その下の Event を作る・読む・更新する・消す。Project と Event は 1 対 n。
- Project と Event のそれぞれに、情報（key と value）、説明文（Document）、検索用の Tag を付ける。Tag で Project と Event を探せる。
- 生成は、Project を指定し、呼び出し側が書く指示文（`instruction`）だけで呼べる。Project と Event に登録した情報と説明文が、背景資料として自動で使われる（12,000 文字まで）。
- 箇条書きからの生成、下書きの校正、再生成、参考文、文体のプリセット、生成履歴の検索は、Project の配下で使える。
- 認証は Bearer トークン。操作ごとの許可はなく、データは API_Client（トークン）と利用者（Owner、`owner_id`）の組で分ける。別の API_Client のデータには届かない。
## ドキュメント
| 読む人 | 文書 |
|---|---|
| API を使う側（Ruby プログラマ） | [TUTORIAL.html](TUTORIAL.html)。ブラウザで開く。Project の作成から生成、校正、履歴、削除までを、実際に動くコードで説明する。 |
| API を AWS 上で動かす提供者（運用者） | [OPERATION.md](OPERATION.md)。環境を作る「構築編」と、運用する「運用編」に分かれている。 |
| ユースケースと、使い分け | [docs/usecases.md](docs/usecases.md) |
| 手元で試す（Mock_Model のローカル API、Sample_Client、Test_Scenario） | [verification/README.md](verification/README.md) |
| CDK の構成 | [cdk/README.md](cdk/README.md) |
## ディレクトリ構成
| パス | 内容 |
|---|---|
| `src/message_api/domain/` | AWS に依存しない純粋な関数と型 |
| `src/message_api/app/` | ユースケースの組み立て |
| `src/message_api/infra/` | DynamoDB・Bedrock・設定読み込みなどの port 実装 |
| `src/message_api/api/` | Lambda ハンドラとルーティング（`routes/` にリソースごとのルート） |
| `src/message_api/workers/` | 削除ワーカー、停滞 Job の回収ワーカー |
| `tests/unit` `tests/property` `tests/integration` `tests/contract` | 単体・プロパティベース・結合・契約テスト |
| `openapi/` | OpenAPI の定義 |
| `verification/` | Verification_Toolkit（Sample_Client、Test_Scenario、examples、ローカル起動） |
| `cdk/` | AWS CDK（Python）。依存は `cdk/requirements.txt` |
## セットアップ
Python 3.12 以上が必要。
```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pip install -r cdk/requirements.txt
```
## テストと lint
```sh
pytest                                  # 既定は Hypothesis の ci プロファイル（200 例）。全体で約 17 分
pytest tests/unit tests/contract tests/integration   # 作業中の確認（約 40 秒）
HYPOTHESIS_PROFILE=quick pytest         # 短縮用（100 例）
(cd cdk && python -m pytest tests)      # CDK のテスト（ルートの pytest には含まれない）
ruff check .
ruff format --check .
mypy src
```
Ruby のテストは `ruby verification/test/run_scenarios_test.rb` と `ruby verification/sample_client/test/message_api_client_test.rb`。
