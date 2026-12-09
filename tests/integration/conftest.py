"""結合テストで共有する fixture（moto のテーブルと JobRepository）。"""

from tests.integration.test_job_repository import repo, table

__all__ = ["repo", "table"]
