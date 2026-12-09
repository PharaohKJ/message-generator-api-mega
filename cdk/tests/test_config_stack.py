"""ConfigStack のアサーションテスト（KMS、Secrets Manager、SSM）。"""

import json
from dataclasses import replace

import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

import settings_data
from config import get_env_config
from stacks.config_stack import ConfigStack


def _template(env_name: str = "dev", **overrides) -> Template:
    app = cdk.App()
    env_config = replace(get_env_config(env_name), **overrides)
    stack = ConfigStack(app, "config", env_config=env_config)
    return Template.from_stack(stack)


def _parameter_value(template: Template, name: str) -> str:
    params = template.find_resources("AWS::SSM::Parameter", {"Properties": {"Name": name}})
    assert len(params) == 1
    return next(iter(params.values()))["Properties"]["Value"]


def test_kms_key_rotation_enabled() -> None:
    _template().has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})


def test_secrets_are_generated_not_hardcoded() -> None:
    template = _template()
    template.resource_count_is("AWS::SecretsManager::Secret", 2)
    for name in ("message-api/dev/client-credentials", "message-api/dev/callback-signing"):
        template.has_resource_properties(
            "AWS::SecretsManager::Secret",
            {
                "Name": name,
                "KmsKeyId": Match.any_value(),
                "GenerateSecretString": Match.any_value(),
            },
        )
    # 値そのもの（SecretString）は構成に含まれない
    for secret in template.find_resources("AWS::SecretsManager::Secret").values():
        assert "SecretString" not in secret["Properties"]


def test_three_ssm_parameters_exist_as_string() -> None:
    template = _template()
    template.resource_count_is("AWS::SSM::Parameter", 3)
    for name in ("model/id", "platforms", "style-presets"):
        template.has_resource_properties(
            "AWS::SSM::Parameter", {"Name": f"/message-api/dev/{name}", "Type": "String"}
        )


def test_model_id_comes_from_env_config() -> None:
    template = _template(model_id="example.model-id-v1")
    assert _parameter_value(template, "/message-api/dev/model/id") == "example.model-id-v1"


def test_platforms_json_has_three_valid_platforms() -> None:
    value = json.loads(_parameter_value(_template(), "/message-api/dev/platforms"))
    platforms = value["platforms"]
    assert [p["id"] for p in platforms] == ["x", "instagram", "facebook"]
    for platform in platforms:
        profile = platform["profile"]
        assert platform["display_name"]
        assert profile["max_length"] > 0
        assert profile["counting_method"] in settings_data.COUNTING_METHODS
        assert profile["max_hashtags"] >= 0
        assert profile["url_counting"] in settings_data.URL_COUNTING_METHODS


def test_style_presets_json_has_single_default_with_japanese() -> None:
    value = json.loads(_parameter_value(_template(), "/message-api/dev/style-presets"))
    presets = value["style_presets"]
    defaults = [p for p in presets if p["default"]]
    assert len(defaults) == 1
    assert defaults[0]["style_parameters"]["output_language"] == "ja"
    assert len({p["id"] for p in presets}) == len(presets)
    for preset in presets:
        params = preset["style_parameters"]
        assert set(params) == {*settings_data.STYLE_CHOICES, "hashtag_count"}
        for key, choices in settings_data.STYLE_CHOICES.items():
            assert params[key] in choices
        assert params["hashtag_count"] >= 0
