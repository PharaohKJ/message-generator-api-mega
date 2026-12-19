#!/usr/bin/env bash
# Mock_Model で Message_API をローカルに起動する（要件 26.5、26.9、26.10）。
#
#   verification/local/start_local.sh            # moto サーバ + SAM Local（Docker が必要）
#   verification/local/start_local.sh --no-sam   # moto サーバ + local_gateway.py（Docker 不要）
#
# 外部のネットワークと AWS の認証情報は使わない（認証情報はダミー値）。
# 起動したら、別の端末で Sample_Client と Test_Scenario を実行できる。標準出力に、そのときの
# 環境変数の例を出す。Ctrl+C か TERM で moto サーバと API を止める。
# SAM あり（既定）のときは、案内する run_scenarios.rb のコマンドに --skip-gateway を付ける。
#
# 環境変数:
#   PYTHON          moto 用の venv を作る Python（既定 python3）
#   MOTO_PORT       moto サーバのポート（既定 5555（macOS は 5000 を AirPlay が使う））
#   API_PORT        API のポート（既定 3000）
#   TOKEN / TOKEN_NO_PERMISSION / TOKEN_OTHER   登録するトークン（既定はローカル専用のダミー）
#   SAM_DOCKER_HOST_ADDR  Lambda のコンテナから見たホスト名（既定 host.docker.internal）
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
VENV="$HERE/.venv"
PYTHON="${PYTHON:-python3}"
MOTO_PORT="${MOTO_PORT:-5555}"
API_PORT="${API_PORT:-3000}"
HOST_ADDR="${SAM_DOCKER_HOST_ADDR:-host.docker.internal}"
USE_SAM=1
[[ "${1:-}" == "--no-sam" ]] && USE_SAM=0

export TOKEN="${TOKEN:-local-token-main}"
export TOKEN_NO_PERMISSION="${TOKEN_NO_PERMISSION:-local-token-noperm}"
export TOKEN_OTHER="${TOKEN_OTHER:-local-token-other}"

# 実環境の認証情報を使わせない
unset AWS_PROFILE AWS_SESSION_TOKEN
export AWS_ACCESS_KEY_ID=dummy AWS_SECRET_ACCESS_KEY=dummy AWS_DEFAULT_REGION=ap-northeast-1

if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON" -m venv "$VENV"
fi
if ! "$VENV/bin/python" -c "import moto.server, aws_lambda_powertools" 2>/dev/null; then
  "$VENV/bin/python" -m pip install --quiet -r "$HERE/requirements.txt"
fi

PIDS=()
# 子プロセスに TERM を送り、終わるのを待つ（SAM Local は終了時にコンテナを片づける）。
# INT・TERM・HUP では、後始末のあとこのスクリプトも終了する。
cleanup() {
  trap - EXIT INT TERM HUP
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do kill -TERM "$pid" 2>/dev/null || true; done
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do wait "$pid" 2>/dev/null || true; done
  # SAM Local は TERM を受けると、warm コンテナを残したまま終わる。起動後に増えた Lambda のコンテナだけを消す。
  if [[ "$USE_SAM" == 1 ]] && command -v docker >/dev/null 2>&1; then
    local id
    for id in $(lambda_containers); do
      [[ " $BEFORE_CONTAINERS " == *" $id "* ]] || docker rm -f "$id" >/dev/null 2>&1 || true
    done
  fi
}
lambda_containers() { docker ps --format '{{.ID}} {{.Image}}' 2>/dev/null | awk '$2 ~ /^public\.ecr\.aws\/lambda\// {printf "%s ", $1}'; }
BEFORE_CONTAINERS=""
if [[ "$USE_SAM" == 1 ]] && command -v docker >/dev/null 2>&1; then BEFORE_CONTAINERS="$(lambda_containers)"; fi
trap cleanup EXIT
trap 'cleanup; exit 143' INT TERM HUP

MOTO_LOG="$HERE/moto.log"
"$VENV/bin/python" "$HERE/moto_server.py" --host 0.0.0.0 --port "$MOTO_PORT" >"$MOTO_LOG" 2>&1 &
PIDS+=($!)
for _ in $(seq 1 60); do
  grep -q '^READY' "$MOTO_LOG" 2>/dev/null && break
  kill -0 "${PIDS[0]}" 2>/dev/null || { echo "moto サーバが起動できませんでした:"; cat "$MOTO_LOG"; exit 1; }
  sleep 0.5
done
grep -q '^READY' "$MOTO_LOG" || { echo "moto サーバの起動がタイムアウトしました:"; cat "$MOTO_LOG"; exit 1; }
echo "moto サーバ: http://127.0.0.1:$MOTO_PORT"

if [[ "$USE_SAM" == 1 ]]; then
  command -v sam >/dev/null || { echo "sam が見つかりません。--no-sam を使うか SAM CLI を入れてください"; exit 1; }
  PYTHON="$VENV/bin/python" "$HERE/build_lambda.sh"
  ADD_HOST=()
  if [[ "$(uname -s)" == "Linux" ]]; then ADD_HOST=(--add-host "$HOST_ADDR:host-gateway"); fi
  echo "SAM Local: http://127.0.0.1:$API_PORT"
  (
    cd "$HERE"
    # exec で sam に置き換え、PIDS の PID を sam 自身にする（TERM が確実に届く）
    exec sam local start-api --template template.yaml --port "$API_PORT" --warm-containers EAGER \
      --parameter-overrides "MotoEndpoint=http://$HOST_ADDR:$MOTO_PORT" \
      ${ADD_HOST[@]+"${ADD_HOST[@]}"}
  ) &
  PIDS+=($!)
else
  "$VENV/bin/python" "$HERE/local_gateway.py" --port "$API_PORT" \
    --moto-endpoint "http://127.0.0.1:$MOTO_PORT" &
  PIDS+=($!)
  echo "local_gateway: http://127.0.0.1:$API_PORT"
fi

SKIP_GATEWAY_OPT=""
[[ "$USE_SAM" == 1 ]] && SKIP_GATEWAY_OPT=" --skip-gateway"

cat <<EOF

別の端末で次を実行する:
  export MESSAGE_API_BASE_URL=http://127.0.0.1:$API_PORT
  export MESSAGE_API_TOKEN=$TOKEN
  export TOKEN=$TOKEN TOKEN_NO_PERMISSION=$TOKEN_NO_PERMISSION TOKEN_OTHER=$TOKEN_OTHER
  ruby verification/run_scenarios.rb${SKIP_GATEWAY_OPT}
EOF
if [[ "$USE_SAM" == 1 ]]; then
  echo "（SAM Local は API Gateway の 401・403 の応答が本物と違うため、--skip-gateway で該当ステップを外す。理由は verification/README.md）"
fi
wait "${PIDS[1]}"
