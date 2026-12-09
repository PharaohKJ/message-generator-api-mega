"""CDK アプリのエントリポイント。

環境名はコンテキストで渡す（例: `cdk synth -c env=prod`）。既定は dev。
1 つの定義から dev / stg / prod を同じ手順で構築・更新する（要件 24.2）。
"""

import aws_cdk as cdk

from config import get_env_config
from stacks.compute_stack import ComputeStack
from stacks.config_stack import ConfigStack
from stacks.data_stack import DataStack
from stacks.observability_stack import ObservabilityStack


def build_app(env_name: str) -> cdk.App:
    """指定した環境のアプリを組み立てる。"""
    env_config = get_env_config(env_name)
    app = cdk.App()
    # 環境ごとの差は環境名と EnvConfig の設定値だけ。スタックの構成は 3 環境で同じ（要件 24.2）。
    # 誤って削除されないよう、保護するデータを持つ環境（prod）では終了保護を有効にする。
    protection = {"termination_protection": env_config.protect_data}
    data = DataStack(
        app, f"message-api-{env_config.name}-data", env_config=env_config, **protection
    )
    config = ConfigStack(
        app, f"message-api-{env_config.name}-config", env_config=env_config, **protection
    )
    # 削除ワーカーの定期起動は ComputeStack の中で作る（スタック間の循環参照を避けるため）。
    observability = ObservabilityStack(
        app, f"message-api-{env_config.name}-observability", env_config=env_config, **protection
    )
    ComputeStack(
        app,
        f"message-api-{env_config.name}-compute",
        env_config=env_config,
        data_stack=data,
        config_stack=config,
        observability_stack=observability,
        **protection,
    )
    return app


if __name__ == "__main__":
    _app = cdk.App()
    _env_name = _app.node.try_get_context("env") or "dev"
    build_app(_env_name).synth()
