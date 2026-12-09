"""Generation_Job に記録するメタデータ（Correlation_ID、モデル識別子、テンプレート版、親 Job_ID）。

- 要件 2.8: Correlation_ID は 1〜128 文字（コードポイント）で、受け取った値のまま記録する。
- 要件 2.9: 生成モデルを呼び出したとき、使った生成モデルの識別子とテンプレート版を記録する。
  一度記録した値は後から変えない。生成モデルを呼ばなかった Job は None のままにする。
- 要件 10.2: 再生成で作る Generation_Job には元の Job_ID を親 Job_ID として記録する。

Correlation_ID と親 Job_ID は ``ResultEnvelope`` にも含まれる。モデル識別子とテンプレート版は
Result_Envelope の項目にないため、Generation_Job にだけ記録する。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from message_api.domain.models import GenerationJob

CORRELATION_ID_MIN_LENGTH = 1
CORRELATION_ID_MAX_LENGTH = 128


def validate_correlation_id(correlation_id: str | None) -> str | None:
    """Correlation_ID を検証し、受け取った値のまま返す（要件 2.8）。

    None（省略）はそのまま通す。1〜128 文字（コードポイント）の範囲外は ValueError にする。
    """
    if correlation_id is None:
        return None
    if not CORRELATION_ID_MIN_LENGTH <= len(correlation_id) <= CORRELATION_ID_MAX_LENGTH:
        raise ValueError(
            f"Correlation_ID は {CORRELATION_ID_MIN_LENGTH}〜"
            f"{CORRELATION_ID_MAX_LENGTH} 文字にしてください"
        )
    return correlation_id


def validate_parent_job_id(parent_job_id: str | None) -> str | None:
    """親 Job_ID を検証して返す（要件 10.2）。None は通し、空文字は ValueError にする。"""
    if parent_job_id is None:
        return None
    if parent_job_id == "":
        raise ValueError("親 Job_ID は空にできません")
    return parent_job_id


def record_model_usage(
    job: GenerationJob,
    *,
    model_id: str,
    template_version: str,
    now: datetime,
) -> GenerationJob:
    """使った生成モデルの識別子とテンプレート版を記録した新しい Generation_Job を返す（要件 2.9）。

    元のオブジェクトは変えない。すでに記録がある場合、同じ値ならそのまま ``job`` を返し、
    異なる値なら記録済みの値を守るため ValueError にする。
    """
    if not model_id or not template_version:
        raise ValueError("モデル識別子とテンプレート版は空にできません")
    if job.model_id is not None or job.template_version is not None:
        if job.model_id == model_id and job.template_version == template_version:
            return job
        raise ValueError("記録済みのモデル識別子・テンプレート版は変更できません")
    return replace(job, model_id=model_id, template_version=template_version, updated_at=now)
