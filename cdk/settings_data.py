"""SSM Parameter Store に置く設定データ（Platform_Profile と Style_Preset）の定義。

コードを変えずに足せるよう、実行時は SSM の JSON を読む（要件 7.11、20.4）。
ここの数値と選択肢は検討用の初期値であり、運用開始前に確認して見直す。
"""

import json
from typing import Any

# Style_Parameters の選択肢（要件 6.2。値は英語の識別子）。API 定義の選択肢と同じものにする。
STYLE_CHOICES: dict[str, list[str]] = {
    "tone": ["friendly", "formal", "casual", "enthusiastic"],
    "writing_style": ["polite", "plain", "conversational"],
    "length": ["short", "medium", "long"],
    "emoji_amount": ["none", "few", "many"],
    "output_language": ["ja", "en"],
}

# 文字数の数え方（要件 7.4）と URL の数え方の選択肢
COUNTING_METHODS = ("code_points", "weighted")
URL_COUNTING_METHODS = ("actual", "fixed_23")

# 初版の Platform（要件 7.3、【要確認】）。数値は検討用の初期値。
PLATFORMS: list[dict[str, Any]] = [
    {
        "id": "x",
        "display_name": "X",
        "profile": {
            "max_length": 280,
            "counting_method": "weighted",
            "max_hashtags": 5,
            "url_counting": "fixed_23",
        },
    },
    {
        "id": "instagram",
        "display_name": "Instagram",
        "profile": {
            "max_length": 2200,
            "counting_method": "code_points",
            "max_hashtags": 30,
            "url_counting": "actual",
        },
    },
    {
        "id": "facebook",
        "display_name": "Facebook",
        "profile": {
            "max_length": 63206,
            "counting_method": "code_points",
            "max_hashtags": 30,
            "url_counting": "actual",
        },
    },
]


def _preset(
    preset_id: str,
    display_name: str,
    description: str,
    *,
    tone: str,
    writing_style: str,
    length: str,
    emoji_amount: str,
    hashtag_count: int,
    output_language: str = "ja",
    default: bool = False,
) -> dict[str, Any]:
    """Style_Preset 1 件分の辞書を作る。"""
    return {
        "id": preset_id,
        "display_name": display_name,
        "description": description,
        "style_parameters": {
            "tone": tone,
            "writing_style": writing_style,
            "length": length,
            "emoji_amount": emoji_amount,
            "hashtag_count": hashtag_count,
            "output_language": output_language,
        },
        "default": default,
    }


# 既定の Style_Preset は 1 つだけ（出力言語は日本語、要件 6.6）。
STYLE_PRESETS: list[dict[str, Any]] = [
    _preset(
        "standard",
        "標準",
        "親しみやすく丁寧な、標準的な文体。",
        tone="friendly",
        writing_style="polite",
        length="medium",
        emoji_amount="few",
        hashtag_count=3,
        default=True,
    ),
    _preset(
        "polite",
        "丁寧",
        "かしこまった丁寧な文体。絵文字は使わない。",
        tone="formal",
        writing_style="polite",
        length="medium",
        emoji_amount="none",
        hashtag_count=2,
    ),
    _preset(
        "casual",
        "カジュアル",
        "くだけた短めの文体。絵文字を多めに使う。",
        tone="casual",
        writing_style="conversational",
        length="short",
        emoji_amount="many",
        hashtag_count=3,
    ),
]


def platforms_json() -> str:
    """Platform_Profile の定義を SSM 用の JSON 文字列にする。"""
    return json.dumps({"platforms": PLATFORMS}, ensure_ascii=False, indent=2)


def style_presets_json() -> str:
    """Style_Preset の定義を SSM 用の JSON 文字列にする。"""
    return json.dumps({"style_presets": STYLE_PRESETS}, ensure_ascii=False, indent=2)
