#!/usr/bin/env bash
# SAM Local 用の Lambda コードを verification/local/build/ に作る。
# src/message_api と、Lambda の実行環境にない依存（aws-lambda-powertools）を同じ場所に置く。
# boto3 は Lambda の python3.12 に入っているので含めない。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
BUILD="$HERE/build"
PYTHON="${PYTHON:-python3}"

rm -rf "$BUILD"
mkdir -p "$BUILD"
cp -R "$ROOT/src/message_api" "$BUILD/message_api"
find "$BUILD" -name '__pycache__' -type d -prune -exec rm -rf {} +
# powertools は純粋な Python のパッケージなので、実行する OS と CPU が違っても使える。
"$PYTHON" -m pip install --quiet --target "$BUILD" --no-compile "aws-lambda-powertools>=3.0"
echo "built: $BUILD"
