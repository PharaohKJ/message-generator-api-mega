"""テスト共通の設定。Hypothesis のプロファイルを登録する。"""

import os

from hypothesis import HealthCheck, settings

# CI 用: 例の数を十分に取る（既定）
settings.register_profile(
    "ci",
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
# 短縮用: 手元で素早く回す。それでも 100 例は確保する
settings.register_profile("quick", max_examples=100, deadline=None)

settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "ci"))
