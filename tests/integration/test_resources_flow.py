"""Project → Event → Info → Document → Tag 検索の端から端のテスト（FEAT-002）。

Lambda の入口（``create_app``）から、``build_dispatcher``、ユースケース、moto の DynamoDB までを
通し、design の表のとおりのステータスを返すことを確かめる。
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

import pytest

from message_api.api.app import create_app
from message_api.domain.api_client import ROUTES
from tests.integration.job_support import table  # noqa: F401
from tests.integration.test_generation_flow import make_dispatcher
from tests.unit.test_api_routing import make_event

OWNER = "owner-1"


class Client:
    """create_app を呼ぶ簡単なクライアント。認証は、API_Client と Owner を引数で切り替える。"""

    def __init__(self, app: Any, client_id: str = "client-1", owner: str = OWNER) -> None:
        self.app = app
        self.client_id = client_id
        self.owner = owner

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, str] | None = None,
        multi: dict[str, list[str]] | None = None,
    ) -> tuple[int, Any]:
        params = {"owner_id": self.owner, **(query or {})}
        event = make_event(
            method,
            path,
            body=body,
            query=params,
            authorizer={"api_client_id": self.client_id},
        )
        if multi is not None:
            event["multiValueQueryStringParameters"] = {"owner_id": [self.owner], **multi}
        result = self.app.resolve(event, None)
        text = result["body"]
        return result["statusCode"], (json.loads(text) if text else None)


@pytest.fixture
def client(table: Any) -> Client:  # noqa: F811
    return Client(create_app(make_dispatcher(table)))


def project(client: Client, **body: Any) -> dict[str, Any]:
    status, created = client.request("POST", "/v1/projects", {"name": "夏祭り", **body})
    assert status == 201
    return created  # type: ignore[no-any-return]


def test_project_の_crud(client: Client) -> None:
    created = project(client)
    assert created["tags"] == []
    assert created["created_at"].endswith("Z")
    pid = created["project_id"]
    assert pid.startswith("prj_")

    assert client.request("GET", f"/v1/projects/{pid}") == (200, created)

    status, updated = client.request(
        "PATCH", f"/v1/projects/{pid}", {"name": "秋祭り", "tags": ["#Rock"]}
    )
    assert status == 200
    assert (updated["name"], updated["tags"], updated["created_at"]) == (
        "秋祭り",
        ["rock"],
        created["created_at"],
    )
    assert updated["updated_at"] >= created["updated_at"]

    status, page = client.request("GET", "/v1/projects")
    assert (status, [p["project_id"] for p in page["items"]]) == (200, [pid])
    assert "next_cursor" not in page

    assert client.request("DELETE", f"/v1/projects/{pid}") == (204, None)
    assert client.request("GET", f"/v1/projects/{pid}")[0] == 404
    assert client.request("DELETE", f"/v1/projects/{pid}")[0] == 404
    assert client.request("GET", "/v1/projects")[1]["items"] == []


def test_project_の作成時の_tags_と_info_は同時に登録される(client: Client) -> None:
    created = project(client, tags=[" #Music ", "music"], info={"会場": "公園", "参加費": "無料"})
    assert created["tags"] == ["music"]
    pid = created["project_id"]
    status, listing = client.request("GET", f"/v1/projects/{pid}/info")
    assert status == 200
    assert [(i["key"], i["value"]) for i in listing["items"]] == [
        ("会場", "公園"),
        ("参加費", "無料"),
    ]


def test_project_の作成の検証と一覧のページング(client: Client) -> None:
    status, body = client.request("POST", "/v1/projects", {"name": ""})
    assert (status, body["error_code"]) == (400, "invalid_request")
    ids = [project(client, name=f"p{i}")["project_id"] for i in range(5)]
    seen: list[str] = []
    cursor: str | None = None
    while True:
        status, page = client.request(
            "GET", "/v1/projects", query={"limit": "2", **({"cursor": cursor} if cursor else {})}
        )
        assert status == 200
        seen += [p["project_id"] for p in page["items"]]
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    assert sorted(seen) == sorted(ids)
    assert len(seen) == len(set(seen))
    status, body = client.request("GET", "/v1/projects", query={"cursor": "broken"})
    assert (status, body["error_code"]) == (400, "invalid_request")


def test_event_の_crud(client: Client) -> None:
    pid = project(client)["project_id"]
    status, event = client.request(
        "POST",
        f"/v1/projects/{pid}/events",
        {"name": "前夜祭", "starts_at": "2026-05-10T18:00:00+09:00"},
    )
    assert status == 201
    assert (event["starts_at"], event["ends_at"], event["project_id"]) == (
        "2026-05-10T18:00:00+09:00",
        None,
        pid,
    )
    path = f"/v1/projects/{pid}/events/{event['event_id']}"
    assert client.request("GET", path) == (200, event)

    # 片方だけの更新は、保存済みの値との組で前後を検査する
    status, body = client.request("PATCH", path, {"ends_at": "2026-05-10T17:00:00+09:00"})
    assert (status, body["errors"][0]["field"]) == (400, "ends_at")
    status, updated = client.request("PATCH", path, {"ends_at": "2026-05-10T20:00:00+09:00"})
    assert (status, updated["ends_at"]) == (200, "2026-05-10T20:00:00+09:00")
    status, cleared = client.request("PATCH", path, {"starts_at": None})
    assert (status, cleared["starts_at"]) == (200, None)

    assert client.request("GET", f"/v1/projects/{pid}/events")[1]["items"][0]["name"] == "前夜祭"
    assert client.request("DELETE", path) == (204, None)
    assert client.request("GET", path)[0] == 404
    assert client.request("GET", f"/v1/projects/{pid}/events")[1]["items"] == []


def test_event_は_project_が違えば_404(client: Client) -> None:
    first = project(client)["project_id"]
    second = project(client)["project_id"]
    _, event = client.request("POST", f"/v1/projects/{first}/events", {"name": "e"})
    wrong = f"/v1/projects/{second}/events/{event['event_id']}"
    assert client.request("GET", wrong)[0] == 404
    assert client.request("PATCH", wrong, {"name": "x"})[0] == 404
    assert client.request("DELETE", wrong)[0] == 404
    assert client.request("POST", "/v1/projects/prj_none/events", {"name": "e"})[0] == 404
    assert client.request("GET", "/v1/projects/prj_none/events")[0] == 404


@pytest.mark.parametrize("encoded", [False, True])
def test_info_の日本語の_key_はエンコードの有無によらず同じ_key_になる(
    client: Client, encoded: bool
) -> None:
    pid = project(client)["project_id"]
    base = f"/v1/projects/{pid}/info/"
    segment = quote("会場") if encoded else "会場"

    status, put = client.request("PUT", base + segment, {"value": "公園"})
    assert (status, put["key"], put["value"]) == (201, "会場", "公園")
    status, again = client.request("PUT", base + segment, {"value": "ホール"})
    assert (status, again["created_at"]) == (200, put["created_at"])
    # エンコードの有無を切り替えて読んでも同じ項目
    for other in (quote("会場"), "会場"):
        status, got = client.request("GET", base + other)
        assert (status, got["value"]) == (200, "ホール")
    assert client.request("DELETE", base + segment) == (204, None)
    assert client.request("GET", base + segment)[0] == 404


def test_info_の検証と件数の上限(client: Client) -> None:
    pid = project(client)["project_id"]
    base = f"/v1/projects/{pid}/info/"
    assert client.request("PUT", base + "a%2Fb", {"value": "v"})[0] == 400
    assert client.request("PUT", base + "k", {"value": ""})[0] == 400
    assert client.request("PUT", base + "k", {})[0] == 400
    for i in range(100):
        assert client.request("PUT", base + f"k{i:03d}", {"value": "v"})[0] == 201
    status, body = client.request("PUT", base + "over", {"value": "v"})
    assert (status, body["error_code"]) == (422, "resource_limit_exceeded")
    assert client.request("PUT", base + "k000", {"value": "新"})[0] == 200
    status, listing = client.request("GET", f"/v1/projects/{pid}/info")
    keys = [i["key"] for i in listing["items"]]
    assert keys == sorted(keys) and len(keys) == 100


def test_event_の_info_と_document(client: Client) -> None:
    pid = project(client)["project_id"]
    _, event = client.request("POST", f"/v1/projects/{pid}/events", {"name": "e"})
    base = f"/v1/projects/{pid}/events/{event['event_id']}"

    assert client.request("PUT", base + "/info/会場", {"value": "ホール"})[0] == 201
    assert client.request("GET", base + "/info/会場")[1]["value"] == "ホール"
    # Project の Info とは別の持ち主
    assert client.request("GET", f"/v1/projects/{pid}/info/会場")[0] == 404

    status, doc = client.request("POST", base + "/documents", {"title": "概要", "body": "本文です"})
    assert status == 201
    assert doc["document_id"].startswith("doc_")
    status, listing = client.request("GET", base + "/documents")
    assert status == 200
    assert listing["items"] == [
        {
            "document_id": doc["document_id"],
            "title": "概要",
            "body_length": 4,
            "created_at": doc["created_at"],
            "updated_at": doc["updated_at"],
        }
    ]
    status, got = client.request("GET", f"{base}/documents/{doc['document_id']}")
    assert (status, got["body"]) == (200, "本文です")

    # Event を削除すると、Info と Document は見えなくなる
    assert client.request("DELETE", base) == (204, None)
    assert client.request("GET", base + "/info")[0] == 404
    assert client.request("GET", base + "/documents")[0] == 404
    assert client.request("PUT", base + "/info/k", {"value": "v"})[0] == 404


def test_document_の_crud_と件数の上限(client: Client) -> None:
    pid = project(client)["project_id"]
    base = f"/v1/projects/{pid}/documents"
    status, doc = client.request("POST", base, {"title": "説明", "body": "はじめの本文"})
    assert status == 201
    path = f"{base}/{doc['document_id']}"

    status, patched = client.request("PATCH", path, {"body": "あとの本文"})
    assert (status, patched["title"], patched["body"]) == (200, "説明", "あとの本文")
    assert client.request("POST", base, {"title": "", "body": "b"})[0] == 400
    assert client.request("DELETE", path) == (204, None)
    assert client.request("GET", path)[0] == 404

    for i in range(20):
        assert client.request("POST", base, {"title": f"t{i}", "body": "b"})[0] == 201
    status, body = client.request("POST", base, {"title": "over", "body": "b"})
    assert (status, body["error_code"]) == (422, "resource_limit_exceeded")
    titles = [d["title"] for d in client.request("GET", base)[1]["items"]]
    assert titles == [f"t{i}" for i in range(20)]


def test_tag_で_project_と_event_を検索できる(client: Client) -> None:
    both = project(client, name="両方", tags=["music", "summer"])["project_id"]
    only = project(client, name="片方", tags=["music"])["project_id"]
    project(client, name="なし")

    def names(query: dict[str, list[str]]) -> list[str]:
        status, page = client.request("GET", "/v1/projects", multi=query)
        assert status == 200
        return sorted(p["name"] for p in page["items"])

    assert names({"tag": ["music"]}) == ["両方", "片方"]
    assert names({"tag": ["music", "#Summer"]}) == ["両方"]
    assert names({"tag": ["none"]}) == []

    status, event = client.request(
        "POST", f"/v1/projects/{both}/events", {"name": "夜", "tags": ["night"]}
    )
    assert status == 201
    client.request("POST", f"/v1/projects/{only}/events", {"name": "昼", "tags": ["day"]})
    status, found = client.request("GET", "/v1/events", multi={"tag": ["night"]})
    assert status == 200
    assert [(e["event_id"], e["project_id"]) for e in found["items"]] == [(event["event_id"], both)]
    status, in_project = client.request(
        "GET", f"/v1/projects/{only}/events", multi={"tag": ["night"]}
    )
    assert (status, in_project["items"]) == (200, [])
    assert client.request("GET", "/v1/events")[0] == 400  # tag が 1 個もない

    # Tag を変えると検索結果に反映され、削除した Project は現れない
    client.request("PATCH", f"/v1/projects/{only}", {"tags": ["summer"]})
    assert names({"tag": ["music"]}) == ["両方"]
    client.request("DELETE", f"/v1/projects/{both}")
    assert names({"tag": ["music"]}) == []
    assert client.request("GET", "/v1/events", multi={"tag": ["night"]})[1]["items"] == []


def test_別の_owner_と別の_api_client_からは届かない(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table))
    mine = Client(app)
    created = project(mine, tags=["x"], info={"k": "v"})
    pid = created["project_id"]
    mine.request("POST", f"/v1/projects/{pid}/documents", {"title": "t", "body": "b"})

    for other in (Client(app, owner="owner-2"), Client(app, client_id="client-2")):
        assert other.request("GET", f"/v1/projects/{pid}")[0] == 404
        assert other.request("PATCH", f"/v1/projects/{pid}", {"name": "x"})[0] == 404
        assert other.request("DELETE", f"/v1/projects/{pid}")[0] == 404
        assert other.request("GET", f"/v1/projects/{pid}/info")[0] == 404
        assert other.request("PUT", f"/v1/projects/{pid}/info/k", {"value": "v"})[0] == 404
        assert other.request("GET", f"/v1/projects/{pid}/documents")[0] == 404
        assert other.request("POST", f"/v1/projects/{pid}/events", {"name": "e"})[0] == 404
        assert other.request("GET", "/v1/projects")[1]["items"] == []
        assert other.request("GET", "/v1/projects", multi={"tag": ["x"]})[1]["items"] == []
    assert mine.request("GET", f"/v1/projects/{pid}")[0] == 200


def _visible_data(client: Client, pid: str, eid: str, jid: str) -> list[Any]:
    """API_Client から見える Project 配下のデータを、すべて読んで並べる。"""
    p, e = f"/v1/projects/{pid}", f"/v1/projects/{pid}/events/{eid}"
    paths = [p, f"{p}/events", e, f"{p}/info", f"{e}/info", f"{p}/candidates"]
    paths.append(f"{p}/generation-jobs/{jid}")
    data = [client.request("GET", path) for path in paths]
    for base in (p, e):
        _, listed = client.request("GET", f"{base}/documents")
        data.append(listed)
        data.extend(
            client.request("GET", f"{base}/documents/{d['document_id']}") for d in listed["items"]
        )
    return data


def test_別の_api_client_はどの操作でも_a_のデータを読めず_書けず_消せない(
    table: Any,  # noqa: F811
) -> None:
    """操作ごとの許可はなく、API_Client の分離はデータのキーで行う（要件 1.2）。

    API_Client A が作った Project、Event、Info、Document、Generation_Job、Candidate に対し、
    別の API_Client B が同じ owner_id で 37 の操作（Platform と Style_Preset の一覧を除く）を
    呼んでも、404 になるか結果に現れず、A のデータは何も変わらない。
    """
    app = create_app(make_dispatcher(table))
    a = Client(app)
    b = Client(app, client_id="client-2")
    pid = project(a, tags=["x"], info={"会場": "公園"})["project_id"]
    p = f"/v1/projects/{pid}"
    status, created = a.request("POST", f"{p}/events", {"name": "前夜祭", "tags": ["x"]})
    assert status == 201
    eid = created["event_id"]
    e = f"{p}/events/{eid}"
    assert a.request("PUT", f"{e}/info/会場", {"value": "講堂"})[0] == 201
    pdoc = a.request("POST", f"{p}/documents", {"title": "説明", "body": "本文"})[1]["document_id"]
    edoc = a.request("POST", f"{e}/documents", {"title": "概要", "body": "本文"})[1]["document_id"]
    status, job = a.request("POST", f"{p}/generation-jobs", {"instruction": "開催を告知する"})
    assert status == 200
    jid, cid = job["job_id"], job["candidates"][0]["candidate_id"]
    before = _visible_data(a, pid, eid, jid)

    not_found = [
        ("GET", p, None),
        ("PATCH", p, {"name": "乗っ取り"}),
        ("DELETE", p, None),
        ("POST", f"{p}/events", {"name": "割り込み"}),
        ("GET", f"{p}/events", None),
        ("GET", e, None),
        ("PATCH", e, {"name": "乗っ取り"}),
        ("DELETE", e, None),
        *(
            case
            for base in (p, e)
            for case in (
                ("GET", f"{base}/info", None),
                ("GET", f"{base}/info/会場", None),
                ("PUT", f"{base}/info/会場", {"value": "乗っ取り"}),
                ("DELETE", f"{base}/info/会場", None),
                ("POST", f"{base}/documents", {"title": "割り込み", "body": "x"}),
                ("GET", f"{base}/documents", None),
            )
        ),
        *(
            case
            for base, doc in ((p, pdoc), (e, edoc))
            for case in (
                ("GET", f"{base}/documents/{doc}", None),
                ("PATCH", f"{base}/documents/{doc}", {"title": "乗っ取り"}),
                ("DELETE", f"{base}/documents/{doc}", None),
            )
        ),
        ("POST", f"{p}/generation-jobs", {"instruction": "告知する"}),
        ("POST", f"{p}/generation-jobs/{jid}/regenerations", {}),
        ("GET", f"{p}/generation-jobs/{jid}", None),
        ("GET", f"{p}/candidates", None),
        ("GET", f"{p}/candidates/{cid}", None),
    ]
    for method, path, body in not_found:
        status, response = b.request(method, path, body)
        assert (status, response["error_code"]) == (404, "not_found"), (method, path)
    # 一覧と Tag 検索には現れない。B が作った Project は A から見えない
    assert b.request("GET", "/v1/projects")[1]["items"] == []
    assert b.request("GET", "/v1/projects", multi={"tag": ["x"]})[1]["items"] == []
    assert b.request("GET", "/v1/events", multi={"tag": ["x"]})[1]["items"] == []
    other_pid = project(b)["project_id"]
    assert a.request("GET", f"/v1/projects/{other_pid}")[0] == 404
    # Owner の削除は、B のデータだけに及ぶ
    assert b.request("DELETE", f"/v1/owners/{OWNER}")[0] == 202
    assert b.request("GET", f"/v1/projects/{other_pid}")[0] == 404

    assert _visible_data(a, pid, eid, jid) == before
    # 確かめた経路が、Platform と Style_Preset の一覧を除くすべての経路を覆っている
    tried = [(m, path) for m, path, _ in not_found] + [
        ("GET", "/v1/projects"),
        ("GET", "/v1/events"),
        ("POST", "/v1/projects"),
        ("DELETE", f"/v1/owners/{OWNER}"),
    ]
    uncovered = {
        (method, pattern)
        for method, pattern, _ in ROUTES
        if pattern not in ("/v1/platforms", "/v1/style-presets")
        and not any(
            m == method and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", pattern), path)
            for m, path in tried
        )
    }
    assert uncovered == set()


def test_owner_id_がなければ_400(client: Client) -> None:
    event = make_event(
        "GET",
        "/v1/projects",
        authorizer={"api_client_id": "client-1"},
    )
    result = client.app.resolve(event, None)
    assert result["statusCode"] == 400
    assert json.loads(result["body"])["errors"][0]["field"] == "owner_id"
