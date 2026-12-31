"""結合テストで共有する fixture（moto のテーブルと Repository）。"""

from tests.integration.job_support import projects, repo, table

__all__ = ["projects", "repo", "table"]
