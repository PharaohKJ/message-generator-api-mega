# verification/local

Mock_Model で Message_API をローカルに起動する（要件 26.5、26.9、26.10）。外部のネットワークと AWS の認証情報は使わない。手順書の本体は [verification/README.md](../README.md)。ここは起動手段の説明。

## 構成

| ファイル | 役割 |
|---|---|
| `start_local.sh` | moto サーバと API をまとめて起動する。専用の venv（`.venv`）を作る。 |
| `moto_server.py` | moto サーバの起動と初期データの投入（テーブル、SSM、シークレット、API_Client 3 件）。 |
| `template.yaml` | `sam local start-api` 用の SAM テンプレート（API ハンドラ、オーソライザー）。 |
| `build_lambda.sh` | `build/` に `src/message_api` と `aws-lambda-powertools` を置く（SAM Local が使う）。 |
| `local_gateway.py` | Docker なしの代替。同じ `lambda_handler` を、API Gateway を真似た HTTP から呼ぶ。 |
| `requirements.txt` | moto サーバ用の依存。 |

## 起動

```
verification/local/start_local.sh            # moto + SAM Local（SAM CLI と Docker が必要）
verification/local/start_local.sh --no-sam   # moto + local_gateway.py（Docker 不要。CI 向け）
```

起動すると、別の端末で使う環境変数が表示される。

```
export MESSAGE_API_BASE_URL=http://127.0.0.1:3000
export MESSAGE_API_TOKEN=local-token-main
export TOKEN=local-token-main TOKEN_OTHER=local-token-other
ruby verification/run_scenarios.rb
```

## Mock_Model への切り替えと接続先

- `MESSAGE_API_MODEL=mock` で Mock_Model になる（`template.yaml` の `ModelMode` パラメーター、既定は `mock`）。環境変数は CDK の `compute_stack` が渡すものと同じ名前で、`handler.py` の `build_dispatcher` が読む。
- AWS の接続先は `AWS_ENDPOINT_URL`（moto サーバ）で差し替える。認証情報は `dummy` を `start_local.sh` が設定する。`AWS_PROFILE` と `AWS_SESSION_TOKEN` は外す。
- Platform と Style_Preset の中身は `cdk/settings_data.py` を読んで SSM に入れる。Platform の ID は小文字（`x`、`instagram`、`facebook`）。
- 開発環境の実モデルに向けるときは、このディレクトリは使わず、`MESSAGE_API_BASE_URL` と `TOKEN` 系の環境変数だけを実環境のものに変える。

## ポート

moto は 5555、API は 3000（`MOTO_PORT`、`API_PORT` で変える）。macOS は 5000 を AirPlay Receiver が使うので避けた。SAM Local のコンテナは `host.docker.internal` で moto に届く。Linux では `start_local.sh` が `--add-host host.docker.internal:host-gateway` を付ける。

## 実環境との差

- `local_gateway.py` は、API Gateway と同じく、パスのパーセントエンコードを復号してハンドラに渡す（`DELETE /v1/owners/{owner_id}` のパスの `owner_id` と、クエリの `owner_id` が同じ Owner になる）。
- `local_gateway.py` は Usage Plan（429）、リクエスト検証（400、413）、API Gateway のタイムアウト（504）を再現しない。401 の本文はゲートウェイレスポンスと同じ形に合わせている（オーソライザーは、認証できた API_Client にすべての経路を許可するので、403 は返らない）。
- SAM Local は、認証に失敗したときの応答が本物と違う（認証ヘッダがない 401 の本文が API Gateway の既定の形になり、未登録のトークンは 502 になる。CDK のゲートウェイレスポンスは適用されない。詳しくは `verification/README.md`）。そのため `--skip-gateway` で、401 を確かめるステップを外す。
