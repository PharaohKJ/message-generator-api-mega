"""Document の 10 操作のルート（Project と Event のそれぞれ 5 操作）。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    observed,
    read_caller,
    read_json_body,
    read_owner_id,
    resource_path_id,
    respond,
)
from message_api.api.validation_resources import (
    validate_document_create,
    validate_document_update,
)
from message_api.domain.api_client import DOCUMENTS_READ, DOCUMENTS_WRITE
from message_api.domain.models import Target

_PROJECT = "/v1/projects/<project_id>/documents"
_EVENT = "/v1/projects/<project_id>/events/<event_id>/documents"


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    def event() -> dict[str, object]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    def target(project_id: str, event_id: str | None) -> Target:
        return Target(
            resource_path_id(project_id),
            None if event_id is None else resource_path_id(event_id),
        )

    # ---- Project の Document ----

    @app.post(_PROJECT)
    @observed(app, DOCUMENTS_WRITE)
    def create_project_document(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_document_create(read_json_body(event()))
        return respond(
            dispatcher.create_document(caller, owner_id, target(project_id, None), request)
        )

    @app.get(_PROJECT)
    @observed(app, DOCUMENTS_READ)
    def list_project_documents(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.list_documents(caller, owner_id, target(project_id, None)))

    @app.get(_PROJECT + "/<document_id>")
    @observed(app, DOCUMENTS_READ)
    def get_project_document(project_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_document(
                caller, owner_id, target(project_id, None), resource_path_id(document_id)
            )
        )

    @app.patch(_PROJECT + "/<document_id>")
    @observed(app, DOCUMENTS_WRITE)
    def update_project_document(project_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_document_update(read_json_body(event()))
        return respond(
            dispatcher.update_document(
                caller, owner_id, target(project_id, None), resource_path_id(document_id), request
            )
        )

    @app.delete(_PROJECT + "/<document_id>")
    @observed(app, DOCUMENTS_WRITE)
    def delete_project_document(project_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.delete_document(
                caller, owner_id, target(project_id, None), resource_path_id(document_id)
            )
        )

    # ---- Event の Document ----

    @app.post(_EVENT)
    @observed(app, DOCUMENTS_WRITE)
    def create_event_document(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_document_create(read_json_body(event()))
        return respond(
            dispatcher.create_document(caller, owner_id, target(project_id, event_id), request)
        )

    @app.get(_EVENT)
    @observed(app, DOCUMENTS_READ)
    def list_event_documents(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(dispatcher.list_documents(caller, owner_id, target(project_id, event_id)))

    @app.get(_EVENT + "/<document_id>")
    @observed(app, DOCUMENTS_READ)
    def get_event_document(project_id: str, event_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_document(
                caller, owner_id, target(project_id, event_id), resource_path_id(document_id)
            )
        )

    @app.patch(_EVENT + "/<document_id>")
    @observed(app, DOCUMENTS_WRITE)
    def update_event_document(project_id: str, event_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_document_update(read_json_body(event()))
        return respond(
            dispatcher.update_document(
                caller,
                owner_id,
                target(project_id, event_id),
                resource_path_id(document_id),
                request,
            )
        )

    @app.delete(_EVENT + "/<document_id>")
    @observed(app, DOCUMENTS_WRITE)
    def delete_event_document(project_id: str, event_id: str, document_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.delete_document(
                caller, owner_id, target(project_id, event_id), resource_path_id(document_id)
            )
        )
