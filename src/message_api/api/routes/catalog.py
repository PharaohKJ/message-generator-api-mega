"""ヘルスチェックと、Platform・Style_Preset の一覧のルート。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import observed, read_caller, respond
from message_api.domain.api_client import PLATFORMS_READ, STYLE_PRESETS_READ


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    @app.get("/health")
    def get_health() -> Response:
        return respond(dispatcher.health())

    @app.get("/v1/platforms")
    @observed(app, PLATFORMS_READ)
    def list_platforms() -> Response:
        return respond(dispatcher.list_platforms(read_caller(app.current_event.raw_event)))

    @app.get("/v1/style-presets")
    @observed(app, STYLE_PRESETS_READ)
    def list_style_presets() -> Response:
        return respond(dispatcher.list_style_presets(read_caller(app.current_event.raw_event)))
