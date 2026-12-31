"""Owner 単位の削除のルート。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import check_path_id, observed, read_caller, respond
from message_api.domain.api_client import OWNERS_DELETE


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    @app.delete("/v1/owners/<owner_id>")
    @observed(app, OWNERS_DELETE)
    def delete_owner(owner_id: str) -> Response:
        caller = read_caller(app.current_event.raw_event)
        # Lambda の残り時間。印付けを途中で止めて 503 にする判定に使う（ないときは止めない）
        remaining = getattr(app.lambda_context, "get_remaining_time_in_millis", None)
        return respond(
            dispatcher.delete_owner(
                caller, check_path_id("owner_id", owner_id), remaining_time_ms=remaining
            )
        )
