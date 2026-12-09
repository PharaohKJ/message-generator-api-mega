"""パッケージが import できることだけを確かめるスモークテスト。"""


def test_パッケージを_import_できる() -> None:
    import message_api
    import message_api.api
    import message_api.app
    import message_api.domain
    import message_api.infra

    assert message_api is not None
