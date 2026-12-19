"""運用者向け CLI（cdk/scripts/manage_clients.py）の結合テスト（moto の DynamoDB）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cdk" / "scripts"))

import manage_clients  # noqa: E402

from message_api.domain.api_client import hash_token  # noqa: E402
from message_api.infra.api_client_store import DynamoApiClientStore  # noqa: E402
from tests.integration.test_api_client_store import store  # noqa: E402, F401


def _token_from(output: str) -> str:
    return next(line[len("token=") :] for line in output.splitlines() if line.startswith("token="))


def test_register_grant_set_limits_reissue_revoke(
    store: DynamoApiClientStore,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    def run(*args: str) -> int:
        return manage_clients.main(["--env", "dev", *args], store=store)

    assert run("register", "--client-id", "rails-app") == 0
    out = capsys.readouterr().out
    token = _token_from(out)
    config = store.get_client("rails-app")
    assert config is not None
    assert f"usage_identifier_key={config.usage_identifier_key}" in out
    assert config.allowed_operations == frozenset()
    assert config.token_hashes == (hash_token(token),)

    assert run("grant", "--client-id", "rails-app", "--operations", "jobs:create", "jobs:read") == 0
    assert run("set-limits", "--client-id", "rails-app", "--daily-job-limit", "5000") == 0
    config = store.get_client("rails-app")
    assert config is not None
    assert config.allowed_operations == frozenset({"jobs:create", "jobs:read"})
    assert config.daily_job_limit == 5000

    capsys.readouterr()
    assert run("reissue", "--client-id", "rails-app") == 0
    new_token = _token_from(capsys.readouterr().out)
    assert run("revoke-token", "--client-id", "rails-app", "--token", token) == 0
    config = store.get_client("rails-app")
    assert config is not None
    assert config.token_hashes == (hash_token(new_token),)


def test_invalid_input_is_rejected_and_keeps_previous_values(
    store: DynamoApiClientStore,  # noqa: F811
) -> None:
    assert manage_clients.main(["--env", "dev", "register", "--client-id", "c1"], store=store) == 0
    # 範囲外の保持期間は拒否し、それまでの値を保つ（要件 21.8）
    code = manage_clients.main(
        ["--env", "dev", "set-limits", "--client-id", "c1", "--retention-days", "0"], store=store
    )
    assert code == 2
    config = store.get_client("c1")
    assert config is not None
    assert config.retention_days == 365
    # 未登録の client_id、未知の操作名、未知の環境名
    assert (
        manage_clients.main(
            ["--env", "dev", "grant", "--client-id", "none", "--operations", "jobs:read"],
            store=store,
        )
        == 2
    )
    assert (
        manage_clients.main(
            ["--env", "dev", "grant", "--client-id", "c1", "--operations", "bogus"], store=store
        )
        == 2
    )
    assert manage_clients.main(["--env", "qa", "register", "--client-id", "c2"], store=store) == 2
