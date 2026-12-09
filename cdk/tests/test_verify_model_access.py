"""verify_model_access.py の引数検査のテスト（AWS は呼ばない）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import verify_model_access  # noqa: E402


def test_dry_run_does_not_call_aws(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("AWS を呼んではいけない")

    monkeypatch.setattr(verify_model_access, "verify", fail)
    assert verify_model_access.main(["--env", "dev", "--dry-run"]) == 0


def test_unknown_env_is_usage_error() -> None:
    assert verify_model_access.main(["--env", "qa", "--dry-run"]) == 2


def test_failure_returns_nonzero(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise RuntimeError("AccessDeniedException")

    monkeypatch.setattr(verify_model_access, "verify", fail)
    assert verify_model_access.main(["--env", "dev"]) == 1


def test_success_returns_zero(monkeypatch) -> None:
    monkeypatch.setattr(verify_model_access, "verify", lambda *_a, **_k: None)
    assert verify_model_access.main(["--env", "prod", "--model-id", "x.y"]) == 0
