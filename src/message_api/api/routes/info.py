"""Info の 8 操作のルート（Project と Event のそれぞれ 4 操作）。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    observed,
    read_caller,
    read_info_key,
    read_json_body,
    read_owner_id,
    resource_path_id,
    respond,
)
from message_api.api.validation_resources import validate_info_put
from message_api.domain.api_client import INFO_READ, INFO_WRITE
from message_api.domain.models import Target

_PROJECT = "/v1/projects/<project_id>/info"
_EVENT = "/v1/projects/<project_id>/events/<event_id>/info"


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    def event() -> dict[str, object]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    def target(project_id: str, event_id: str | None) -> Target:
        return Target(
            resource_path_id(project_id),
            None if event_id is None else resource_path_id(event_id),
        )

    # ---- Project の Info ----

    @app.get(_PROJECT)
    @observed(app, INFO_READ)
    def list_project_info(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.list_info(caller, owner_id, target(project_id, None)))

    @app.get(_PROJECT + "/<key>")
    @observed(app, INFO_READ)
    def get_project_info(project_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_info(caller, owner_id, target(project_id, None), read_info_key(key))
        )

    @app.put(_PROJECT + "/<key>")
    @observed(app, INFO_WRITE)
    def put_project_info(project_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        value = validate_info_put(read_json_body(event()))
        return respond(
            dispatcher.put_info(
                caller, owner_id, target(project_id, None), read_info_key(key), value
            )
        )

    @app.delete(_PROJECT + "/<key>")
    @observed(app, INFO_WRITE)
    def delete_project_info(project_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.delete_info(caller, owner_id, target(project_id, None), read_info_key(key))
        )

    # ---- Event の Info ----

    @app.get(_EVENT)
    @observed(app, INFO_READ)
    def list_event_info(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.list_info(caller, owner_id, target(project_id, event_id)))

    @app.get(_EVENT + "/<key>")
    @observed(app, INFO_READ)
    def get_event_info(project_id: str, event_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_info(caller, owner_id, target(project_id, event_id), read_info_key(key))
        )

    @app.put(_EVENT + "/<key>")
    @observed(app, INFO_WRITE)
    def put_event_info(project_id: str, event_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        value = validate_info_put(read_json_body(event()))
        return respond(
            dispatcher.put_info(
                caller, owner_id, target(project_id, event_id), read_info_key(key), value
            )
        )

    @app.delete(_EVENT + "/<key>")
    @observed(app, INFO_WRITE)
    def delete_event_info(project_id: str, event_id: str, key: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.delete_info(
                caller, owner_id, target(project_id, event_id), read_info_key(key)
            )
        )
