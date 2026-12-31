"""Project の 5 操作のルート。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    observed,
    read_caller,
    read_json_body,
    read_owner_id,
    read_query,
    resource_path_id,
    respond,
)
from message_api.api.validation_resources import (
    validate_list_query,
    validate_project_create,
    validate_project_update,
)
from message_api.domain.api_client import PROJECTS_READ, PROJECTS_WRITE


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    def event() -> dict[str, object]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    @app.post("/v1/projects")
    @observed(app, PROJECTS_WRITE)
    def create_project() -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_project_create(read_json_body(event()))
        return respond(dispatcher.create_project(caller, owner_id, request))

    @app.get("/v1/projects")
    @observed(app, PROJECTS_READ)
    def list_projects() -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        query = validate_list_query(read_query(event()))
        return respond(dispatcher.list_projects(caller, owner_id, query))

    @app.get("/v1/projects/<project_id>")
    @observed(app, PROJECTS_READ)
    def get_project(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.get_project(caller, owner_id, resource_path_id(project_id)))

    @app.patch("/v1/projects/<project_id>")
    @observed(app, PROJECTS_WRITE)
    def update_project(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_project_update(read_json_body(event()))
        return respond(
            dispatcher.update_project(caller, owner_id, resource_path_id(project_id), request)
        )

    @app.delete("/v1/projects/<project_id>")
    @observed(app, PROJECTS_WRITE)
    def delete_project(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.delete_project(caller, owner_id, resource_path_id(project_id)))
