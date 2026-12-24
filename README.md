# message-generator-api

投稿文などのメッセージを、Amazon Bedrock で生成・校正する API（Message_API）。仕様は `.kiro/specs/message-generator-api/` にある。
API を使う側（Ruby プログラマ向け）のチュートリアルは [TUTORIAL.html](TUTORIAL.html)。ブラウザで開く。
API を AWS 上で動かす提供者（運用者）向けの手順書は [OPERATION.md](OPERATION.md)。環境を作る「構築編」と、動いている環境を運用する「運用編」に分かれている。

告知の運用に合わせた指定（案内内容、固定ハッシュタグ、URL の扱い、関連 URL、仮決めの日時、プロジェクト情報）と、ユースケースの一覧は [docs/usecases.md](docs/usecases.md)。
## ディレクトリ構成

| パス | 内容 |
|---|---|
| `src/message_api/domain/` | AWS に依存しない純粋な関数と型 |
| `src/message_api/app/` | ユースケースの組み立て |
| `src/message_api/infra/` | DynamoDB・Bedrock・設定読み込みなどの port 実装 |
| `src/message_api/api/` | Lambda ハンドラとルーティング |
| `tests/unit` `tests/property` `tests/integration` | 単体・プロパティベース・結合テスト |
| `verification/` | Verification_Toolkit（Sample_Client、Test_Scenario など） |
| `cdk/` | AWS CDK（Python）。依存は `cdk/requirements.txt` |

## セットアップ

Python 3.12 以上が必要。

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## テストと lint

```sh
pytest                                  # 既定は Hypothesis の ci プロファイル（200 例）
HYPOTHESIS_PROFILE=quick pytest         # 短縮用（100 例）
ruff check .
ruff format --check .
mypy src
```
