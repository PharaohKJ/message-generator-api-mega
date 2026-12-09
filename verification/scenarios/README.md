# verification/scenarios

Message_API の各操作を確かめる Test_Scenario（YAML）を置くディレクトリ。形式は [SCHEMA.md](SCHEMA.md) を参照。実行器は [run_scenarios.rb](../run_scenarios.rb)、使い方は手順書 [verification/README.md](../README.md) にある。

## 使う環境変数

| 環境変数 | 内容 |
|---|---|
| `TOKEN` | 正常に使える API_Client のトークン。すべての操作を許可されている。 |
| `TOKEN_NO_PERMISSION` | 認証はできるが、どの操作も許可されていない API_Client のトークン。403 の確認に使う。 |
| `TOKEN_OTHER` | `TOKEN` とは別の API_Client のトークン。別の API_Client のデータが見えないことの確認と、同じ Idempotency_Key の独立の確認に使う。すべての操作を許可されている。 |

接続先は環境変数 `MESSAGE_API_BASE_URL`（または実行器の `--base-url`）で指定する。実行のオプションと終了コードは、手順書 [verification/README.md](../README.md) を参照。

## ファイル

| ファイル | 操作 |
|---|---|
| `01_health.yaml` | `GET /health` |
| `02_catalog.yaml` | `GET /v1/platforms`、`GET /v1/style-presets` |
| `03_generate.yaml` | `POST /v1/generation-jobs`（generate） |
| `04_from_bullets_and_proofread.yaml` | `POST /v1/generation-jobs`（from_bullets、proofread） |
| `05_regenerate.yaml` | `POST /v1/generation-jobs/{job_id}/regenerations` |
| `06_get_job.yaml` | `GET /v1/generation-jobs/{job_id}` |
| `07_candidates.yaml` | `GET /v1/candidates`、`GET /v1/candidates/{candidate_id}` |
| `08_delete_owner.yaml` | `DELETE /v1/owners/{owner_id}` |

名前に `mock` を含むシナリオは、Mock_Model のしるしを使うので、Mock_Model で起動した Message_API でだけ成り立つ。

## 静的な確認

実行できる Message_API がなくても、次のコマンドでシナリオの形式と OpenAPI との整合を確かめられる。

```
pytest tests/unit/test_scenarios_static.py
```
