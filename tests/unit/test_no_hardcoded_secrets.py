"""秘密情報がソースコードと構成の定義に書かれていないことの静的検査（要件 24.3）。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = (ROOT / "cdk", ROOT / "src")
EXCLUDED_PARTS = {"__pycache__", "cdk.out", ".venv", ".pytest_cache", ".mypy_cache"}
# 検査の対象にしない（検査用の正規表現そのものを含むため）
SELF = {Path(__file__).resolve(), (ROOT / "cdk/tests/test_environments.py").resolve()}

# シークレットらしい値の形。正規表現は文字列を分割して書き、このファイル自身に一致しないようにする。
SECRET_PATTERNS = {
    "AWS アクセスキー ID": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "秘密鍵": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "SecretString の直書き": re.compile(r"""SecretString["']?\s*[:=]\s*["'][^"']+["']"""),
    "aws_secret_access_key": re.compile(r"aws_secret_access_key\s*[=:]\s*\S+", re.IGNORECASE),
    "password の直書き": re.compile(r"""password\s*[=:]\s*["'][^"'\s]{3,}["']""", re.IGNORECASE),
    "bearer トークンの直書き": re.compile(r"""Bearer\s+[A-Za-z0-9._-]{20,}"""),
}


def _source_files() -> list[Path]:
    files = []
    for base in SCAN_DIRS:
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".json", ".md", ".txt", ".yaml"}:
                continue
            if EXCLUDED_PARTS & set(path.parts) or path.resolve() in SELF:
                continue
            files.append(path)
    return files


@pytest.mark.parametrize("label", SECRET_PATTERNS)
def test_no_secret_like_values_in_source(label: str) -> None:
    pattern = SECRET_PATTERNS[label]
    hits = [
        str(path.relative_to(ROOT))
        for path in _source_files()
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert not hits, f"{label} らしい値が含まれています: {hits}"


def test_scan_covers_cdk_and_src() -> None:
    names = {p.name for p in _source_files()}
    assert {"app.py", "config.py", "compute_stack.py", "bootstrap.py"} <= names
