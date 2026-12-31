# Message_API 運用手順書（提供者向け）

この API を AWS 上で動かし、利用者（Rails アプリなど）に使わせる提供者（運用者）のための手順書である。利用者向けの説明は [TUTORIAL.html](TUTORIAL.html) にある。手順は、コピーして実行できるコマンドで説明する。

## どちらを読むか

| 状況 | 読む章 |
|---|---|
| 初めて環境を作る（デプロイする） | [構築編](#構築編) を上から順に読む。終わったら運用編に進む。 |
| すでに動いている環境を運用する（利用者の登録、URL の案内、障害の切り分けなど） | [運用編](#運用編) だけを読む。構築編を読む必要はない。 |

コマンドは、特に断らない限りリポジトリのルートで実行する。`<env>` は `dev`、`stg`、`prod` のどれかに、`<ACCOUNT_ID>` は AWS アカウント ID に、`<api-id>` は API Gateway の ID に置き換える。実行結果の例では、アカウント ID、URL、トークンを伏せている。

---

# 構築編

初めて環境を作る人向けである。前提、クォータの引き上げ、ブートストラップ、Bedrock の有効化、デプロイ、デプロイ直後の確認、環境ごとの違い、更新・ロールバック・削除を扱う。

## 動かすもの

環境（`dev`、`stg`、`prod`）ごとに、4 つの CloudFormation スタックを作る。

| スタック | 内容 |
|---|---|
| `message-api-<env>-data` | DynamoDB の単一テーブルと KMS キー |
| `message-api-<env>-config` | KMS キー、Secrets Manager のシークレット、SSM パラメータ（モデル識別子など） |
| `message-api-<env>-observability` | ロググループ、Logs Insights の保存クエリ、メトリクスフィルター、削除ワーカーの定期起動 |
| `message-api-<env>-compute` | Lambda 4 つ（API ハンドラ、オーソライザー、削除ワーカー、停滞 Job の回収ワーカー）、API Gateway のリージョン REST API、Usage Plan |

生成には Amazon Bedrock（既定は `amazon.nova-lite-v1:0`、東京リージョン）を使う。常時動くサーバーはなく、課金は使った分だけである（運用編の「費用」）。

## 前提

| 項目 | 内容 |
|---|---|
| AWS アカウント | 東京リージョン（`ap-northeast-1`）で使う。リージョンはコードで固定していない。デプロイ先は AWS CLI の設定のリージョンで決まるので、`export AWS_REGION=ap-northeast-1 AWS_DEFAULT_REGION=ap-northeast-1` で明示するとよい。 |
| 権限 | デプロイには、CloudFormation を通じて IAM、Lambda、API Gateway、DynamoDB、KMS、Secrets Manager、SSM、CloudWatch Logs、EventBridge Scheduler を作れる権限が要る。この権限は個別に洗い出していない。dev のデプロイは、これらを作れる IAM ユーザーで行った。 |
| Python | 3.12 以上 |
| Node.js と AWS CDK CLI | `npm install -g aws-cdk`（動作を確認した版は 2.1150.0） |
| AWS CLI | v2。認証情報は default プロファイルなどで設定しておく。 |
| Docker | 要らない。Lambda のコードは Docker でのビルドをせずに、ディレクトリをそのまま取り込む。 |

作業用の Python 環境を作る。`cdk/cdk.json` は、ルートの `.venv` の Python で CDK アプリを動かす。

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pip install -r cdk/requirements.txt
export PYTHONPATH=src   # manage_clients.py と verify_model_access.py が message_api を読むために必要
```

## クォータを引き上げる（デプロイの前に 1 回）

生成は最大 25 秒（Sync_Timeout）待つため、API Gateway の統合タイムアウトを 60,000 ms に設定している。既定の上限は 29,000 ms なので、アカウントとリージョンごとに、デプロイの前にクォータの引き上げが要る。**承認前にデプロイすると、メソッドの作成が失敗する。**

クォータは Service Quotas の「Maximum integration timeout in milliseconds」（API Gateway、リージョン REST API）で、クォータコードは `L-E5AE38E3` である。現在の値を確かめる。

```sh
aws service-quotas get-service-quota --service-code apigateway --quota-code L-E5AE38E3 \
  --region ap-northeast-1 --query 'Quota.[QuotaName,Value]' --output text
```

```
Maximum integration timeout in milliseconds	60000.0
```

値が 60000.0 未満なら、引き上げを申請する。

```sh
aws service-quotas request-service-quota-increase --service-code apigateway \
  --quota-code L-E5AE38E3 --desired-value 60000 --region ap-northeast-1
```

申請の状況は、次のコマンドで見る。`Status` が `APPROVED` になるまで、デプロイしない。今回のアカウントでは、申請は即時に承認された。承認までの時間はアカウントによって変わる。

```sh
aws service-quotas list-requested-service-quota-change-history-by-quota \
  --service-code apigateway --quota-code L-E5AE38E3 --region ap-northeast-1 \
  --query 'RequestedQuotas[].[Status,DesiredValue]' --output text
```

```
APPROVED	60000.0
```

## CDK をブートストラップする（アカウントとリージョンごとに 1 回）

```sh
cdk bootstrap aws://<ACCOUNT_ID>/ap-northeast-1
```

既にブートストラップ済みかは、`aws cloudformation describe-stacks --stack-name CDKToolkit --region ap-northeast-1 --query 'Stacks[0].StackStatus' --output text` が `CREATE_COMPLETE`（または `UPDATE_COMPLETE`）を返すかで分かる。

## Bedrock のモデルアクセスを有効にする

東京リージョンで、`cdk/config.py` の `EnvConfig.model_id` のモデル（既定は `amazon.nova-lite-v1:0`）へのアクセスを、Bedrock コンソールで有効にする。有効にしたら、このモデルを実際に呼べるか確かめる。

```sh
.venv/bin/python cdk/scripts/verify_model_access.py --env <env>
```

```
モデルを呼び出せました: env=dev model_id=amazon.nova-lite-v1:0
```

呼べなければ非ゼロで終了する。引数だけを検査する `--dry-run` もある。

```sh
.venv/bin/python cdk/scripts/verify_model_access.py --env dev --dry-run
```

```
[dry-run] env=dev model_id=amazon.nova-lite-v1:0（AWS は呼びません）
```

## デプロイする

テンプレートの生成だけで、構成の誤りを先に確かめられる（AWS には何も作らない）。

```sh
(cd cdk && cdk synth -c env=<env> -q)
```

デプロイは、4 つのスタックをまとめて行う。

```sh
(cd cdk && cdk deploy --all -c env=<env>)
```

IAM の変更の確認が出たら、内容を見て承認する。承認を省くときは `--require-approval never` を付ける。

## デプロイ直後の確認

### URL と /health

デプロイが終わると、compute スタックの出力に `RestApiEndpoint<ハッシュ>` が出る。値は `https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>/` の形である。利用者に渡す URL は、この末尾の `/` を除いた形にする。あとから URL を調べる方法は、運用編の「接続先 URL を調べる」にある。

`/health` は認証が要らない。

```sh
export MESSAGE_API_BASE_URL=https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>
curl -s -w '\n%{http_code}\n' "$MESSAGE_API_BASE_URL/health"
```

```
{"status": "ok", "service": "message-api", "version": "0.1.0"}
200
```

### 認証なしと認証ありの応答

デプロイ直後と、更新の後に行う。

```sh
# 認証なしでは 401
curl -s -w '\n%{http_code}\n' "$MESSAGE_API_BASE_URL/v1/platforms"
```

```
{"error_code": "unauthorized", "message": "認証情報を確認できません", "retryable": false, "job_id": null, "errors": []}
401
```

登録したクライアント（`platforms:read` を許可したもの）のトークンでは 200 になる。登録の手順は運用編の「利用者を登録する」にある。トークンは環境変数から渡し、コマンドの履歴に残さない。

```sh
export MESSAGE_API_TOKEN=<トークン>   # 保管先から貼り付ける。履歴に残したくなければ、先頭にスペースを入れる設定などを使う
curl -s -H "Authorization: Bearer $MESSAGE_API_TOKEN" -w '\n%{http_code}\n' "$MESSAGE_API_BASE_URL/v1/platforms"
```

応答の本文は `{"items": [...]}` で、`x`、`instagram`、`facebook` の 3 つが入る（最後の行が `200`）。403 になるときは運用編の「監視とトラブルシュート」を見る。

### Ruby の例と全シナリオを実行する

Ruby 3 系があれば、`verification/examples/` の例と `run_scenarios.rb` を、デプロイした環境に向けて実行できる。テスト用の API_Client（`dev-e2e-main`、`dev-e2e-noperm`、`dev-e2e-other`）の登録とトークンの置き場所は、[verification/README.md](verification/README.md) の「デプロイ済み環境に対する実行」に従う。トークンは git 管理外の `verification/.dev-tokens.env` に置く。

```sh
source verification/.dev-tokens.env
export MESSAGE_API_BASE_URL=https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>
ruby verification/examples/03_generate.rb          # 01〜07 も同じ
ruby verification/run_scenarios.rb --skip-mock --skip-nondeterministic
```

実モデルを呼ぶため、`--skip-mock` と `--skip-nondeterministic` を必ず付ける。実モデルの出力は実行ごとに変わり、モデルの出力が想定どおりでないために、シナリオが失敗することがある（「既知の制限」）。実行の後始末（Owner の削除）は、同じ README の「後始末」に従う。生成のシナリオは日次上限（既定 1,000 件）を使うので、続けて何度も実行しない。

## 環境ごとの違い

3 環境は同じ定義から、同じ手順で作る。差は環境名と `cdk/config.py` の `EnvConfig` の値だけである。

| 項目 | dev | stg | prod |
|---|---|---|---|
| `protect_data` | false | false | true |
| スタックの終了保護 | なし | なし | あり |
| DynamoDB、KMS、Secrets Manager、ロググループの削除時 | 削除する | 削除する | 残す（RETAIN） |

`protect_data` が true の環境（prod）では、スタックの終了保護が有効になり、誤ってスタックを削除できない。そのほかの `EnvConfig` の主な値は次のとおりで、3 環境とも同じ既定である。

| 値 | 既定 | 内容 |
|---|---|---|
| `model_id` | `amazon.nova-lite-v1:0` | 生成モデルの識別子 |
| `sync_timeout_seconds` | 25 | 生成の完了を待つ秒数（20〜60） |
| `rate_limit_per_second`、`rate_limit_burst` | 10、20 | 既定の Usage Plan の 1 秒あたりの上限とバースト |
| `api_clients` | 空 | API_Client ごとに 1 秒あたりの上限を変えるときの設定 |
| `api_domain_name`、`api_certificate_arn` | 空 | 独自ドメインを使うときの設定 |

## 更新・ロールバック・削除

### 更新する

コードや `EnvConfig` を変えたら、まずテストと差分を確かめてからデプロイする。

```sh
.venv/bin/pytest
(cd cdk && ../.venv/bin/python -m pytest tests)
(cd cdk && cdk diff --all -c env=<env>)      # 変更される内容の確認。AWS は変更しない
(cd cdk && cdk deploy --all -c env=<env>)
```

`cdk diff` に、コードを変えていないのに Lambda の層（`AWSLambdaPowertoolsPythonV3-python312-x86_64`）の版の変更が出ることがある。層の ARN は、AWS が公開する SSM パラメータ `/aws/service/powertools/python/x86_64/python3.12/latest` から読むため、デプロイのたびに最新の版に追従する。

### 旧い構造のデータを dev から消す（初回のみ）
2.0.0 の構造（Project 配下のキー）にする前に作った Job と Candidate は、キー（SK）の形が違うので、新しいコードは読まない。削除ワーカーが誤って扱わないよう、新しいコードを dev にデプロイする**前に**消す。対象は SK が `JOB#` か `CAND#` で始まる項目だけで、API_Client（`PROFILE`）、日次カウンタ（`QUOTA#`）、冪等性（`IDEM`）は残る。`--env` は `dev` だけを受け付ける（stg と prod は対象外）。
```sh
.venv/bin/python cdk/scripts/purge_legacy_items.py --env dev --dry-run   # 件数だけを表示する
.venv/bin/python cdk/scripts/purge_legacy_items.py --env dev             # 削除する
```
削除は元に戻せない。`--dry-run` の件数を確かめてから実行する。AWS の認証情報と、テーブルの読み書き権限が要る。
### ロールバックする

- デプロイが途中で失敗したときは、CloudFormation が自動で直前の状態に戻す。`--no-rollback` は使わない。原因は `cdk deploy` の出力と、CloudFormation のイベントに出る。
- 新しいモデルを呼べないと分かったとき（`verify_model_access.py` が非ゼロで終了する）は、`EnvConfig.model_id` を前の値に戻して、再デプロイする。
- 適用が成功したあとにコードを戻すときは、git で前の版に戻して、再デプロイする。Lambda の段階的デプロイ（CodeDeploy）は、初版では使わない。

### 削除する（dev のみ）

dev と stg は、DynamoDB、KMS キー、Secrets Manager、ロググループもあわせて削除される（`protect_data` が false のため）。

```sh
(cd cdk && cdk destroy --all -c env=dev)
```

`manage_clients.py` が作った API キー（`message-api-<env>-<client-id>`）は、スタックの外にあるので、`cdk destroy` では消えない。不要なら、キーの ID を調べて削除する。

```sh
aws apigateway get-api-keys --name-query message-api-dev --region ap-northeast-1 --query 'items[].[id,name]' --output text
aws apigateway delete-api-key --api-key <key-id> --region ap-northeast-1
```

prod は、スタックの終了保護が有効で、`cdk destroy` は失敗する。データを残す設定（RETAIN）でもあるので、prod の削除は、終了保護を外し、残ったリソースを別に削除する手順になる。誤操作を避けるため、この手順書では扱わない。

---

# 運用編

すでに動いている環境を運用する人向けである。構築編を読まなくても、この編だけで実行できる。新しい環境を作るときだけ、構築編を読む。

## 運用に必要なもの

| 項目 | 内容 |
|---|---|
| AWS の認証情報 | AWS CLI v2 の default プロファイルなどで設定しておく。環境が動いているアカウントのものを使う。 |
| 権限 | `manage_clients.py` には、環境のテーブルの読み書き、API Gateway の Usage Plan と API キーの参照・作成、compute スタックの出力の読み取り（`cloudformation:DescribeStacks`）の権限が要る。ログの確認には CloudWatch Logs の読み取りが、削除ワーカーの手動起動には Lambda の `InvokeFunction` が要る。モデルの変更だけは、デプロイの権限（CDK CLI と、CloudFormation を通じて各リソースを更新できる権限）も要る。 |
| リポジトリと Python 環境 | リポジトリをクローンし、ルートに `.venv` を作る（Python 3.12 以上）。 |
| リージョン | 東京（`ap-northeast-1`）。`manage_clients.py` の `--region` の既定も東京なので、通常は指定しない。 |
| 環境名 | `dev`、`stg`、`prod` のどれか。以降の `<env>` に入れる。 |

Python 環境は、初回だけ次のように作る。

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
export PYTHONPATH=src   # manage_clients.py と verify_model_access.py が message_api を読むために必要
```

コマンドは、特に断らない限りリポジトリのルートで実行する。この編の手順で使う名前は次のとおりである。

| 名前 | 内容 |
|---|---|
| `message-api-<env>-compute` | CloudFormation のスタック。API Gateway の URL が、この出力にある。 |
| `message-api-<env>` | DynamoDB のテーブルと、API Gateway の既定の Usage Plan |
| `message-api-<env>-<client-id>` | `register` が作る API キー |
| `message-api-<env>-deletion-worker` | 削除ワーカーの Lambda 関数 |

## 接続先 URL を調べる

利用者に伝える接続先 URL は、`manage_clients.py` の `endpoint` で調べる。読み取りだけで、トークンなどの秘密は出ない。標準出力に URL を 1 行だけ出すので、スクリプトからも使える。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> endpoint
```

```
https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>
```

末尾に `/` は付かない。利用者には、この形のまま渡す（TUTORIAL.html も、末尾に `/` を付けない前提で書いてある）。URL を取得できなければ、理由を標準エラーに出して、終了コード 2 で終わる。たいていは、スタックが無い（環境名の誤り、まだデプロイしていない）か、`cloudformation:DescribeStacks` の権限が無い場合である。

`manage_clients.py` を使わずに調べることもできる。

- CloudFormation のコンソール（東京リージョン）で、スタック `message-api-<env>-compute` を開き、「出力」タブの `RestApiEndpoint<ハッシュ>` の値を読む。
- aws コマンドで取り出す。値は `/` で終わるので、利用者に渡すときは末尾の `/` を除く。

  ```sh
  aws cloudformation describe-stacks --stack-name message-api-<env>-compute --region ap-northeast-1 \
    --query "Stacks[0].Outputs[?starts_with(OutputKey,'RestApiEndpoint')].OutputValue" --output text
  ```

  ```
  https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>/
  ```

URL が正しいかは、認証が要らない `/health` で確かめられる。

```sh
export MESSAGE_API_BASE_URL=$(.venv/bin/python cdk/scripts/manage_clients.py --env <env> endpoint)
curl -s -w '\n%{http_code}\n' "$MESSAGE_API_BASE_URL/health"
```

```
{"status": "ok", "service": "message-api", "version": "0.1.0"}
200
```

## 利用者に渡すもの

利用者に渡すのは、URL とトークンである。あわせて、使える操作の一覧と上限を伝え、使い方の説明として TUTORIAL.html を渡す。

| 渡すもの | 内容 | 調べ方 |
|---|---|---|
| URL | `https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>`（末尾の `/` なし） | `manage_clients.py --env <env> endpoint`。`register` と `reissue` の出力の `endpoint_url:` にも出る。 |
| トークン | API_Client（利用者ごとの登録）ごとに発行する。Rails 側では環境変数や Credentials に置いてもらう。 | `register` と `reissue` の出力の `token=` の値。1 回しか表示されない。 |
| 使える操作 | `grant` で許可した操作名の一覧 | 「使える操作を許可する」 |
| 上限 | 1 秒あたり（既定 10 件、バースト 20）、1 日あたりの Generation_Job 数、Job と Candidate の保持期間（Project、Event、Info、Document は、利用者が消すまで残る） | 「保持期間と上限を設定する」 |
| 使い方の説明 | [TUTORIAL.html](TUTORIAL.html)（ブラウザで開く） | ― |

渡すときの注意は次のとおりである。

- トークンは再表示できない。`register` の出力を端末のログや画面共有に残さず、パスワードマネージャーなどに保管してから、利用者に安全な経路（暗号化したメッセージ、共有のシークレット管理など）で渡す。メールやチャットに平文で貼らない。
- 利用者がトークンをなくしたら、再表示はできないので、`reissue` で新しいトークンを発行して渡し直す（「トークンを再発行する・古いトークンを失効させる」）。
- 流量キー（`usage_identifier_key`）は利用者に渡さない。API キーの値と同じなので、提供者側で保管する。
- 1 つのトークンを複数の環境や複数の利用者で共有しない。利用者ごとに API_Client を分けると、データの区分、上限、失効を利用者ごとに扱える。

## 利用者を登録する

利用者 1 組（Rails アプリ 1 つなど）が 1 つの API_Client に当たる。登録は `cdk/scripts/manage_clients.py` で行う。サブコマンドは `register`、`grant`、`revoke-operations`、`set-limits`、`ensure-api-key`、`reissue`、`revoke-token`、`endpoint` である。`--help` で一覧を確認できる。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --help
```

共通の引数は `--env`（必須）、`--table-name`（省略すると `message-api-<env>`）、`--region`（既定は `ap-northeast-1`）である。

### 登録する（register）

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> register --client-id rails-app
```

```
登録しました: client_id=rails-app
usage_identifier_key=<流量キー>
許可する操作は空です。grant で追加してください。
API キーを作りました: name=message-api-<env>-rails-app
Usage Plan message-api-<env> に関連付けました
--- 利用者に渡す情報 ---
endpoint_url: https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>
token=<トークン>
token は再表示できません。安全な場所に記録してください。
```

出力の末尾の「利用者に渡す情報」が、利用者に渡す URL とトークンである。`usage_identifier_key` は提供者が保管する値で、利用者には渡さない。

`register` は次の 3 つを行う。

1. トークンの SHA-256 ハッシュと流量キー（`usage_identifier_key`）を DynamoDB に登録する。保存するのはハッシュだけなので、**トークンは再表示できない**。
2. 流量キーと同じ値の API キー（名前 `message-api-<env>-<client-id>`）を作る。
3. その API キーを、既定の Usage Plan（`message-api-<env>`）に関連付ける。

API Gateway の API キーの取得元がオーソライザーなので、流量キーと同じ値の API キーが Usage Plan に無いと、その API_Client の全操作が 403 になる。`register` が API キーまで作るので、手作業は要らない。API キーの作成は冪等で、同じ値の API キーが既にあれば何もしない。なお、同じ `--client-id` の `register` を再実行すると「登録済み」で終了コード 2 になる。

接続先 URL を取得できないとき（スタックが無い、`cloudformation:DescribeStacks` の権限が無いなど）は、登録とトークンの表示はそのまま行い、「利用者に渡す情報」に `endpoint_url:` の行が出ない。標準エラーに次の案内が出るが、終了コードは変わらない。`endpoint` で URL を確かめて、トークンと一緒に渡す。

```
接続先 URL を取得できませんでした（スタック message-api-<env>-compute を読めません（AccessDenied））。manage_clients.py --env <env> endpoint で確認してください
```

登録のあとで API キーの作成に失敗したとき（権限の不足など）は、登録とトークンは済んでいて（「利用者に渡す情報」も表示される）、`ensure-api-key` を実行するよう案内が出て終了コード 1 になる。原因を直してから、次の `ensure-api-key` を実行する。

Usage Plan `message-api-<env>` が無い（compute スタックをデプロイしていない）ときは、何も登録せずに、次のメッセージで終了コード 2 になる。

```
実行できません: Usage Plan message-api-dev が見つかりません。先に cdk deploy で compute スタックをデプロイしてください
```

登録の保持期間などの既定値は、保持期間 365 日、日次の作成上限 1,000 件である。変えるときは `register` に `--retention-days`、`--daily-job-limit` を付けるか、あとで `set-limits` を使う。

### API キーだけが無い API_Client（ensure-api-key）

API キーに対応する前に登録した API_Client など、登録はあるが API キーが無いものには、`ensure-api-key` を使う。DynamoDB の登録から流量キーを読み、API キーと関連付けを作る。トークンも API キーの値も、接続先 URL も表示しない。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> ensure-api-key --client-id rails-app
```

作ったときは `API キーを作りました: name=message-api-<env>-rails-app` と出る。既にあるときは何も変えず、次のように出る。

```
API キーは既にあります。変更しませんでした
```

`EnvConfig.api_clients` で API_Client ごとに上限を変える場合は、CDK が API_Client 用の Usage Plan と API キー（値は同じ流量キー）を作る。同じ値の API キーがどこかの Usage Plan に既にあれば、`ensure-api-key` は何もしない。詳しくは [cdk/README.md](cdk/README.md) の「API_Client の登録」を参照する。

## 使える操作を許可する・取り消す

### 許可する（grant）

登録直後の API_Client は、どの操作も許可されていない。利用者に使わせる操作を、空白区切りで指定する。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> grant --client-id rails-app \
  --operations platforms:read style_presets:read projects:read projects:write events:read events:write \
  info:read info:write documents:read documents:write jobs:create jobs:regenerate jobs:read candidates:read
```

```
許可しました: rails-app: platforms:read style_presets:read projects:read projects:write events:read events:write info:read info:write documents:read documents:write jobs:create jobs:regenerate jobs:read candidates:read
```

`--operations` には、操作名を別々の引数として渡す。1 つの引用符で囲むと「未知の操作」になる。

| 操作名 | 呼べるエンドポイント | 許可すると利用者ができること |
|---|---|---|
| `platforms:read` | `GET /v1/platforms` | 投稿先（Platform）の一覧を取る |
| `style_presets:read` | `GET /v1/style-presets` | 文体の既定（Style_Preset）の一覧を取る |
| `projects:read` | `GET /v1/projects`、`GET /v1/projects/{project_id}` | プロジェクトの一覧（Tag で検索）と取得 |
| `projects:write` | `POST /v1/projects`、`PATCH`、`DELETE /v1/projects/{project_id}` | プロジェクトの作成、更新、削除 |
| `events:read` | `GET /v1/projects/{project_id}/events`、`GET .../events/{event_id}`、`GET /v1/events`（Tag で検索） | イベントの一覧、取得、検索 |
| `events:write` | `POST /v1/projects/{project_id}/events`、`PATCH`、`DELETE .../events/{event_id}` | イベントの作成、更新、削除 |
| `info:read` | `GET .../info`、`GET .../info/{key}`（プロジェクトとイベント） | 情報（key と value）の一覧と取得 |
| `info:write` | `PUT`、`DELETE .../info/{key}`（プロジェクトとイベント） | 情報の登録（上書き）と削除 |
| `documents:read` | `GET .../documents`、`GET .../documents/{document_id}`（プロジェクトとイベント） | 説明文の一覧と取得 |
| `documents:write` | `POST .../documents`、`PATCH`、`DELETE .../documents/{document_id}`（プロジェクトとイベント） | 説明文の作成、更新、削除 |
| `jobs:create` | `POST /v1/projects/{project_id}/generation-jobs` | 文章の生成、箇条書きからの生成、校正を依頼する |
| `jobs:regenerate` | `POST /v1/projects/{project_id}/generation-jobs/{job_id}/regenerations` | 生成した案を再生成する |
| `jobs:read` | `GET /v1/projects/{project_id}/generation-jobs/{job_id}` | Generation_Job の状態と結果を取る |
| `candidates:read` | `GET /v1/projects/{project_id}/candidates`、`GET .../candidates/{candidate_id}` | これまでに提示した文章の一覧と個別の案を取る |
| `owners:delete` | `DELETE /v1/owners/{owner_id}` | Owner_ID 単位で、自分の API_Client のデータを削除する |
通常の利用者には `owners:delete` 以外の 14 個を許可し、削除の操作は、利用者が自分で呼ぶ必要があると決めたときに足す。何を許可するかは提供者が決める。操作を許可していない API_Client が呼ぶと 403 になる。

### 取り消す（revoke-operations）

取り消しは `revoke-operations` で、操作名を空白区切りで指定する。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> grant --client-id rails-app --operations owners:delete
.venv/bin/python cdk/scripts/manage_clients.py --env <env> revoke-operations --client-id rails-app --operations owners:delete
```

```
許可しました: rails-app: owners:delete
取り消しました: rails-app: owners:delete
```

オーソライザーの判定結果は約 60 秒キャッシュされるので、変更が利用者の呼び出しに反映されるまで、最大で約 60 秒かかる。

## 保持期間と上限を設定する（set-limits）

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> set-limits --client-id rails-app \
  --retention-days 180 --daily-job-limit 5000
```

```
設定しました: rails-app
```

指定した項目だけを更新する。範囲外の値は拒否し、それまでの値を保つ。

| 項目 | 範囲 | 既定 | 効果 |
|---|---|---|---|
| `--retention-days` | 1〜3,650 | 365 | Generation_Job と Candidate を残す日数。過ぎたものを削除ワーカーが物理削除する（1 時間ごと）。短くすると、次の起動（最長 1 時間後）から新しい期間で削除する。 |
| `--daily-job-limit` | 1〜1,000,000 | 1,000 | 1 日に作れる Generation_Job の数。超えると 429（`daily_quota_exceeded`）になり、翌日の日本時間 0 時まで受け付けない。 |
| `--rate-limit-per-second` | 1〜1,000 | 10 | **DynamoDB の登録に保存されるだけで、現在のコードは読まない**（下の注意）。 |

1 秒あたりの上限は、API Gateway の Usage Plan が決める。既定は `EnvConfig` の `rate_limit_per_second`=10 とバースト 20 で、API_Client ごとに変えるには `EnvConfig.api_clients` に `ApiClientRateLimit` を追加して再デプロイする（[cdk/README.md](cdk/README.md)）。`set-limits --rate-limit-per-second` を変えても、実際の上限は変わらない。

## トークンを再発行する・古いトークンを失効させる

`reissue` は新しいトークンを発行して、接続先 URL と並べて表示する。**古いトークンは自動では失効せず**、`revoke-token` で失効させるまで有効なままである。利用者が新しいトークンに切り替えたことを確かめてから、古いほうを失効させる。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> reissue --client-id rails-app
```

```
--- 利用者に渡す情報 ---
endpoint_url: https://<api-id>.execute-api.ap-northeast-1.amazonaws.com/<env>
token=<新しいトークン>
token は再表示できません。安全な場所に記録してください。
古い認証情報は revoke-token で失効させるまで有効です。
```

接続先 URL を取得できないときは、`register` と同じく、`endpoint_url:` の行が出ず、標準エラーに案内が出る。終了コードは変わらない。

```sh
.venv/bin/python cdk/scripts/manage_clients.py --env <env> revoke-token --client-id rails-app --token <古いトークン>
```

```
失効させました: rails-app
```

`--token` には、トークン本体か、その SHA-256（16 進 64 文字）を渡す。失効したトークンは、オーソライザーのキャッシュが切れる最大で約 60 秒のあいだ、まだ通ることがある。トークンが漏れたときは、先に `reissue` で新しいトークンを渡してから、古いトークンを失効させる。急ぐときは、新しいトークンを渡すのを待たずに失効させ、そのあいだの停止を受け入れる。

## Owner 単位の削除の依頼に応える

利用者（Rails アプリ）は、`owners:delete` を許可されていれば、`DELETE /v1/owners/{owner_id}` を自分で呼んで、Owner_ID 単位でデータを削除できる。TUTORIAL.html の削除の章に呼び方がある。提供者が代わりに消す操作は無いので、`owners:delete` を許可していない利用者から削除の依頼を受けたときは、先に `grant` で許可して、利用者に呼んでもらう。

API は 202 を返し、その時点で、その Owner の Project（配下の Event、Info、Document を含む）、Job、Candidate は、検索結果や取得から見えなくなる（論理削除）。物理削除は、削除ワーカーが 1 時間ごとに行う。すぐ消す必要があるときは、削除ワーカーを手動で起動する。

Project が非常に多く、Lambda の残り時間が 5 秒を切ったとき、または同じ Project への同時の書き込みとの競合がやり直しても続いたときは、API は途中で止めて 503（`service_unavailable`、`retryable` は true）を返す。API のログに `Owner の削除で、印を付け終える前に止めた: marked=<印を付けた件数> remaining=<残りの件数>` が ERROR で出る。それまでに見えなくした Project は戻らないので、利用者に同じ要求を送り直してもらえば、残りを受け付ける。

```sh
aws lambda invoke --function-name message-api-<env>-deletion-worker --region ap-northeast-1 /tmp/deletion-worker.json
cat /tmp/deletion-worker.json
```

応答の例は次のとおりである（件数は例）。`complete` が `false` なら、時間内に終わらなかったので、もう一度起動する。`overdue` は、期限（24 時間）を過ぎてから削除した項目の数である。

```
{"scanned": 120, "deleted_expired": 0, "deleted_owner": 118, "overdue": 0, "complete": true}
```

Idempotency_Key の記録は Owner 単位ではないので残り、48 時間で自動的に消える。

## モデルを変える

構築に近い作業だが、運用の範囲として扱う。`cdk/config.py` の `EnvConfig.model_id` を変えて再デプロイする。SSM の `/message-api/<env>/model/id` と Lambda の環境変数 `MESSAGE_API_MODEL_ID` が同時に更新され、適用後に作る Generation_Job から新しいモデルを使う。再デプロイには、CDK CLI（`npm install -g aws-cdk`）と、`cdk/` の Python 依存（`pip install -r cdk/requirements.txt`）が要る。手順は次のとおり。

1. 適用の**前に**、新しいモデルを呼べるか確かめる。失敗したら、適用せずに `model_id` を元に戻す。

   ```sh
   .venv/bin/python cdk/scripts/verify_model_access.py --env <env> --model-id <新しいモデル識別子>
   ```

   ```
   モデルを呼び出せました: env=<env> model_id=<新しいモデル識別子>
   ```

2. `EnvConfig.model_id` を書き換えて、デプロイする。

   ```sh
   (cd cdk && cdk deploy --all -c env=<env>)
   ```

3. 適用後に、環境の設定どおりのモデルを呼べることをもう一度確かめる。

   ```sh
   .venv/bin/python cdk/scripts/verify_model_access.py --env <env>
   ```

デプロイが失敗したときは CloudFormation が直前の状態に戻す。新しいモデルを呼べないと分かったときは、`EnvConfig.model_id` を前の値に戻して、もう一度デプロイする。

推論プロファイル（`apac.*` など）を使うモデルに変えるときは、先に `cdk/stacks/compute_stack.py` の Bedrock 権限へ、そのプロファイルの ARN を足す。初版は、東京で推論プロファイルなしに呼べる Amazon Nova Lite を既定にしている。

## 監視とトラブルシュート

### ログとメトリクス

| 種類 | 場所 |
|---|---|
| API ハンドラのログ | CloudWatch Logs の `/message-api/<env>/api` |
| オーソライザーのログ（認証の失敗） | `/message-api/<env>/authorizer` |
| 削除ワーカーのログ | `/message-api/<env>/deletion-worker` |
| 停滞 Job の回収ワーカーのログ | `/message-api/<env>/stale-job-reaper` |
| メトリクス | CloudWatch の名前空間 `MessageApi/<env>`。メトリクス名は `ProcessingTime`、`RequestCount`、`Http4xxCount`、`Http5xxCount`、`ModelInvocationCount`、`InputTokens`、`OutputTokens` |

ログは構造化（JSON）で、`job_id`、`correlation_id`、`api_client_id`、`operation`、`http_status`、`error_code`、`duration_ms` のフィールドを持つ。保持期間は 90 日である。

Logs Insights の保存クエリが 3 つある。CloudWatch コンソールの Logs Insights で、保存したクエリから選ぶ。

| 保存クエリ | 使い方 |
|---|---|
| `message-api-<env>/search-by-job-id` | `JOB_ID_HERE` を調べる Job_ID に書き換える |
| `message-api-<env>/search-by-correlation-id` | `CORRELATION_ID_HERE` を利用者から聞いた Correlation_ID に書き換える |
| `message-api-<env>/errors-5xx` | `http_status` が 500 以上のログを新しい順に出す |

コマンドで調べるときは、`start-query` と `get-query-results` を使う（過去 24 時間の 5xx の例）。

```sh
NOW=$(date +%s)
QID=$(aws logs start-query --region ap-northeast-1 \
  --log-group-names /message-api/<env>/api /message-api/<env>/authorizer \
  --start-time $((NOW-86400)) --end-time $NOW \
  --query-string 'fields @timestamp, operation, api_client_id, http_status, error_code, job_id | filter http_status >= 500 | sort @timestamp desc | limit 20' \
  --query queryId --output text)
sleep 5
aws logs get-query-results --region ap-northeast-1 --query-id "$QID"
```

直近のログをそのまま見るには、`aws logs tail /message-api/<env>/api --since 1h --region ap-northeast-1` を使う。メトリクスの名前は `aws cloudwatch list-metrics --namespace MessageApi/<env> --region ap-northeast-1` で確かめられる。アラームと通知は、初版には無い（「既知の制限」）ので、定期的にログとメトリクスを見る。

### よくある症状

| 症状 | 原因と見るところ |
|---|---|
| 登録した API_Client の全操作が 403（`forbidden`） | 原因は 2 つある。1 つ目は、流量キーと同じ値の API キーが Usage Plan に無いこと。`ensure-api-key --client-id <ID>` を実行する（冪等）。2 つ目は、その操作を許可していないこと。`grant` で足す。許可の変更は最大で約 60 秒かかって反映する。API キーが無効になっている場合も 403 になる（`ensure-api-key` は警告を出すだけで、有効にはしない。`aws apigateway update-api-key` で有効にする）。どちらも、API ハンドラのログには何も残らない（API Gateway かオーソライザーで止まるため）。 |
| 401（`unauthorized`） | トークンの付け忘れ、誤り、未登録、失効。オーソライザーのログ（`/message-api/<env>/authorizer`）を見る。新しいトークンは `reissue` で発行できる。 |
| 429 が多い（`rate_limit_exceeded`） | 1 秒あたりの上限（既定は 10 件、バースト 20）を超えた。`Retry-After: 1` で、待てば通る。上限を上げるなら `EnvConfig.api_clients` に API_Client ごとの上限を設定して再デプロイする（[cdk/README.md](cdk/README.md)）。Generation_Job は作られない。 |
| 429 で `daily_quota_exceeded` | 1 日の作成上限に達した。`retryable` は false で、`quota_reset_at`（翌日の日本時間 0 時）まで受け付けない。`set-limits --daily-job-limit` で上限を上げる。 |
| 500（`internal_error`） | `errors-5xx` の保存クエリで、`error_code` と `job_id` を確かめる。多くは、モデルの出力が不正で、JSON を解析できなかった場合である（次の行）。 |
| 500 で、メッセージが「モデルの出力が不正です」 | 実モデル（Amazon Nova Lite）の出力を解析できず、やり直しも失敗した。2.0.0 より前の構造での dev の記録では、モデルを呼んだ要求 307 件のうち 7 件（約 2%）。解析の失敗そのものは 44 回あり、多くは 2 回目で回復した。ログでは `bedrock_model` に記録される。利用者は、新しい Idempotency_Key で 1 回やり直す（TUTORIAL.html の指示）。 |
| 422（`length_limit_unmet`） | 文字数の上限以下の案が得られなかった。2.0.0 より前の dev の記録では 307 件のうち 2 件。同じ依頼では同じ結果になるので、利用者に依頼を変えてもらう。 |
| 504（`timeout`） | 2 つの出どころがある。API ハンドラが Sync_Timeout（既定 25 秒）以内に完了しなかったときと、API Gateway の統合タイムアウト（60 秒）を超えたとき。2.0.0 より前の dev の生成の応答時間は、中央値 0.88 秒、95 パーセンタイル 2.0 秒、最大 5.5 秒だった。多発するなら、メトリクス `ProcessingTime` と、Bedrock の状況を見る。処理が止まったままの Job は、回収ワーカーが 5 分ごとに `timeout` で終了させる。 |
| 503（`model_unavailable`） | Bedrock を一時的に呼べない。`verify_model_access.py --env <env>` で確かめる。モデルのアクセス権限、リージョン、スロットリングを見る。`retryable` は true。 |
| 503（`service_unavailable`）で、`/health` も 503 | 起動時の読み込みに失敗している。ログに `起動時に必要な項目を読み込めなかった: <項目名>` が出る。項目名は `model_id`、`platforms`、`style_presets`（SSM パラメータ）、`client_credentials_secret`（Secrets Manager）、`model`、`sync_timeout`（Lambda の環境変数）のどれか。値はログに出ない。該当の SSM パラメータやシークレットがあるか、Lambda の実行ロールに読む権限があるかを確かめる。起動時にだけ読み込むので、直したあとは、デプロイし直すなどして、新しい実行環境で試す【未検証】。 |
| 422（`resource_limit_exceeded`） | Info（100 件）か Document（20 件）の件数の上限を超えた。利用者に、不要なものを消してもらう。Tag の 20 個の上限を超えたときは、入力の誤りとして 400（`invalid_request`）になる。 |
| 409（`concurrent_update`） | 同じ Project や Event への同時の書き込み（更新、Info の登録、Event や Document の作成、削除）が競合して、3 回のやり直しでも解けなかった。DynamoDB のトランザクションの競合（`TransactionConflict`）も含む。`retryable` は true。少し待って送り直す。 |
| 503（`service_unavailable`）で、`/health` は 200 | DynamoDB が一時的に使えない（スロットリングなど）か、Owner の削除を途中で止めた（「Owner 単位の削除の依頼に応える」）。`retryable` は true。少し待って送り直す。多発するなら、テーブルのメトリクス（スロットリング）を見る。 |
| 404 | 存在しないパスか、存在しない（または削除済みの）Project、Event、Job、Candidate。API Gateway は存在しないパスも 404 にそろえている。 |

利用者から問い合わせがあったときは、Correlation_ID か `job_id` を聞いて、`search-by-correlation-id` か `search-by-job-id` で、どの操作で何が起きたかを探す。

## 費用の目安

具体的な金額は、使い方と時期で変わるので書かない。課金される項目は次のとおりである。

| サービス | 課金の対象 |
|---|---|
| Lambda | 呼び出し回数と実行時間（API ハンドラ、オーソライザー、削除ワーカー、回収ワーカー）。回収ワーカーは 5 分ごと、削除ワーカーは 1 時間ごとに動く。 |
| API Gateway | リクエスト数（リージョン REST API） |
| DynamoDB | オンデマンドの読み書きと、保存量、ポイントインタイムリカバリ |
| Bedrock | モデルごとの、入力と出力のトークン数。`InputTokens`、`OutputTokens` のメトリクスで追える。 |
| CloudWatch | ログの取り込みと保存（保持 90 日）、カスタムメトリクス |
| KMS、Secrets Manager | キーとシークレットの月額、API 呼び出し |

使っていない時間も、KMS キー、Secrets Manager のシークレット、DynamoDB の保存量、定期起動の Lambda は課金される。

---

# 既知の制限
- オーソライザーのキャッシュのキーに `context.resourcePath` を使っている（経路ごとに許可の判定を分けるため）。API Gateway がこの値をキャッシュのキーに使えることは、AWS 上で確かめていない【要確認】。dev に初めてデプロイしたときに、部分的な権限の API_Client で、許可した操作が通り、許可していない操作が 403 になることを確かめる。通らないときは `cdk/stacks/compute_stack.py` の `IdentitySource` を `context.path` に変える。キャッシュが経路をまたいで共有されても、API が context の許可した操作の一覧を見て 403 にするので、許可していない操作は通らない。ただしその場合は、別の経路の判定がキャッシュされているあいだ（60 秒まで）、許可した操作も 403 になることがある。
- Event 検索（`GET /v1/events`）の並びは、Project をまたぐと、厳密な作成の新しい順にならない。
- Info の key に使える文字は、文字（漢字、かな、英字など）、数字、`_`、半角の空白、一部の半角の記号に限る。全角の記号（`・`、`（` など）を含む key は 400 `invalid_request` になる。API Gateway が、日本語の key のパスを `event["path"]` に復号して渡すか、エンコードしたまま渡すかは、AWS 上で確かめていない【要確認】。どちらでも同じ結果になるよう作っている（復号されたときは、ハンドラが key に使えない文字をエンコードし直す）。dev に初めてデプロイしたときに、オーソライザーの `context.resourcePath` の確認と合わせて、`PUT .../info/会場` と `PUT .../info/会場・アクセス` が、それぞれ 201 と 400 になることを確かめる。
- 生成のとき、同じ Project と Event の直近 50 件の案の本文を、重複を避けるためにモデルへの入力に入れる。この部分は背景資料の 12,000 文字の予算に数えないので、長い案の多い Project では、入力が大きくなり応答時間が延びることがある。

- コールバック、PubSub、Content_Policy の本番実装（Guardrails）は、初版にない。Content_Policy は素通りの実装で、エラーコードだけを予約している。
- アラームと運用者への通知（CloudWatch Alarms と SNS）は、初版にない。ログとメトリクスまでを作っている。
- プロジェクト単位のレート制限は、初版にない。流量は API_Client 単位である。
- `set-limits --rate-limit-per-second` は保存されるだけで、実際の 1 秒あたりの上限には使われない。上限は Usage Plan（`EnvConfig`）で決まる。
- Nova Lite の出力を解析できず 500 になることが、2.0.0 より前の dev の測定で約 2% あった。そのときの記録では、失敗したシナリオは実行ごとに違った。提供者側で防ぐ手段は、初版にはない。
- TLS 1.2 以上の強制は、独自ドメインを使うときだけ設定できる（`EnvConfig` の `api_domain_name`、`api_certificate_arn`）。API Gateway の既定のエンドポイントは HTTPS のみだが、TLS の最低バージョンは指定できない。
- AZ の停止に対する実地確認（障害注入）は、していない（【要確認】）。
