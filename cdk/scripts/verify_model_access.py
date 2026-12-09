"""環境のモデル識別子で Bedrock を呼べるかを、デプロイ前後に確かめるスモーク（要件 24.7）。

指定した環境の ``EnvConfig.model_id`` で Bedrock の Converse を 1 回だけ軽く呼ぶ。
呼び出せなければ非ゼロで終了する。モデル識別子を変えるときは、適用の前にこのスクリプトを
実行し、失敗したら ``EnvConfig`` の ``model_id`` を前の値に戻す。

AWS の認証情報（と bedrock:InvokeModel の権限）がある環境でだけ動かす。
``--dry-run`` は AWS を呼ばず、引数と環境名の検査だけを行う。
使い方: ``python scripts/verify_model_access.py --env dev [--model-id ID] [--dry-run]``
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

# cdk/ 直下の config を import できるようにする
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import ENV_NAMES, get_env_config  # noqa: E402

# 東京リージョン（要件のリージョン固定）
REGION = "ap-northeast-1"
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="環境のモデル識別子で Bedrock を呼べるか確かめる")
    parser.add_argument("--env", required=True, help=f"環境名（{', '.join(ENV_NAMES)}）")
    parser.add_argument(
        "--model-id",
        default=None,
        help="確かめるモデル識別子。省略すると EnvConfig の model_id を使う",
    )
    parser.add_argument("--region", default=REGION)
    parser.add_argument("--dry-run", action="store_true", help="AWS を呼ばず引数だけを検査する")
    return parser


def verify(model_id: str, region: str) -> None:
    """Converse を 1 回呼ぶ。呼べなければ例外を送出する。"""
    import boto3

    client = boto3.client("bedrock-runtime", region_name=region)
    client.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": "ok"}]}],
        inferenceConfig={"maxTokens": 8},
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        model_id = args.model_id or get_env_config(args.env).model_id
    except ValueError as error:
        print(f"引数の誤り: {error}", file=sys.stderr)
        return EXIT_USAGE
    if not model_id.strip():
        print("引数の誤り: モデル識別子が空です", file=sys.stderr)
        return EXIT_USAGE
    if args.dry_run:
        print(f"[dry-run] env={args.env} model_id={model_id}（AWS は呼びません）")
        return EXIT_OK
    try:
        verify(model_id, args.region)
    except Exception as error:
        # 原因を運用者に示す（要件 24.7）。応答の本文は出さない。
        print(
            f"モデルを呼び出せません: {model_id}: {type(error).__name__}: {error}", file=sys.stderr
        )
        return EXIT_FAILED
    print(f"モデルを呼び出せました: env={args.env} model_id={model_id}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
