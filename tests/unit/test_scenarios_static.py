"""Test_Scenario（verification/scenarios/*.yaml）の静的な確認（要件 20.1）。

Message_API を動かさずに、シナリオの形式と OpenAPI との整合、区分の網羅を確かめる。
形式は verification/scenarios/SCHEMA.md に定めた。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCENARIO_DIR = ROOT / "verification" / "scenarios"
OPENAPI_PATH = ROOT / "openapi" / "message-api-v1.yaml"

CATEGORIES = {"normal", "invalid_input", "idempotent_retry", "auth_failure", "behavior"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
OPERATORS = {
    "eq",
    "ne",
    "exists",
    "type",
    "contains",
    "not_contains",
    "contains_all",
    "count",
    "count_gte",
    "count_lte",
    "gt",
    "gte",
    "lt",
    "lte",
}
JSON_TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}
ENV_NAMES = {"TOKEN", "TOKEN_OTHER", "RANDOM_ID"}
SCENARIO_KEYS = {"name", "description", "operation", "category", "requirements", "steps"}
OPTIONAL_SCENARIO_KEYS = {"real_model"}
STEP_KEYS = {"request", "expect", "capture", "reuse_idempotency_key", "gateway"}
REQUEST_KEYS = {"method", "path", "headers", "body"}
EXPECT_KEYS = {"status", "json", "headers"}

JSON_PATH = re.compile(r"^\$(\.[A-Za-z_][A-Za-z0-9_]*|\[(\d+|-\d+|\*)\])*$")
DOLLAR_REF = re.compile(r"\$\{([^}]*)\}")
CAPTURE_REF = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
REQUIREMENT_NUMBER = re.compile(r"^\d+\.\d+$")

# 操作ごとに当てはまる区分（SCHEMA.md の「区分の網羅」）。
# GET の idempotent_retry は同じ操作の繰り返し、PUT・PATCH・DELETE は同じ結果になることの確認。
# /health は認証が不要なので auth_failure は除く。
# Project・Event・Document の作成は Idempotency-Key を使わず、再送の判定をしないので、
# idempotent_retry は除く
# （再送しても別のリソースができることは behavior のシナリオで確かめる）。
ALL_FOUR = {"normal", "invalid_input", "idempotent_retry", "auth_failure"}
NO_RETRY = {"normal", "invalid_input", "auth_failure"}
REQUIRED_CATEGORIES: dict[str, set[str]] = {
    "getHealth": {"normal", "idempotent_retry"},
    "listPlatforms": {"normal", "idempotent_retry", "auth_failure"},
    "listStylePresets": {"normal", "idempotent_retry", "auth_failure"},
    "createProject": NO_RETRY,
    "listProjects": ALL_FOUR,
    "getProject": ALL_FOUR,
    "updateProject": ALL_FOUR,
    "deleteProject": ALL_FOUR,
    "searchEvents": ALL_FOUR,
    "createEvent": NO_RETRY,
    "listEvents": ALL_FOUR,
    "getEvent": ALL_FOUR,
    "updateEvent": ALL_FOUR,
    "deleteEvent": ALL_FOUR,
    **{
        f"{verb}{who}Info": ALL_FOUR
        for verb in ("list", "get", "put", "delete")
        for who in ("Project", "Event")
    },
    **{
        f"{verb}{who}Document{'s' if verb == 'list' else ''}": NO_RETRY
        if verb == "create"
        else ALL_FOUR
        for verb in ("create", "list", "get", "update", "delete")
        for who in ("Project", "Event")
    },
    "createGenerationJob": ALL_FOUR,
    "getGenerationJob": ALL_FOUR,
    "createRegeneration": ALL_FOUR,
    "searchCandidates": ALL_FOUR,
    "getCandidate": ALL_FOUR,
    "deleteOwnerData": ALL_FOUR,
}
# Mock_Model のしるしと、そのしるしを使うステップが期待するエラーコード
MOCK_MARKS = {
    "[mock:too_long]": "length_limit_unmet",
    "[mock:duplicate]": "no_new_candidate",
    "[mock:unavailable]": "model_unavailable",
}


def _load_openapi() -> dict[str, Any]:
    with OPENAPI_PATH.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


OPENAPI = _load_openapi()
ERROR_CODES: set[str] = set(OPENAPI["components"]["schemas"]["ErrorCode"]["enum"])


def _operations() -> list[tuple[str, re.Pattern[str], str, set[int]]]:
    """(HTTP メソッド, パスの正規表現, operationId, 定義されたステータス) の一覧。"""
    found = []
    for path, item in OPENAPI["paths"].items():
        pattern = re.compile("^" + re.sub(r"\{[^}]+\}", r"[^/]+", path) + "$")
        for method, op in item.items():
            statuses = {int(code) for code in op["responses"]}
            found.append((method.upper(), pattern, op["operationId"], statuses))
    return found


OPERATIONS = _operations()


def _load_scenarios() -> list[tuple[str, dict[str, Any]]]:
    scenarios: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(SCENARIO_DIR.glob("*.yaml")):
        with path.open(encoding="utf-8") as f:
            for doc in yaml.safe_load_all(f):
                if doc is not None:
                    scenarios.append((path.name, doc))
    return scenarios


SCENARIOS = _load_scenarios()
SCENARIO_IDS = [f"{file}:{doc.get('name')}" for file, doc in SCENARIOS]


def _strings(value: Any) -> list[str]:
    """入れ子の値から、文字列（連想配列のキーを含む）をすべて集める。"""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in _strings(k) + _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _dollar_refs(text: str) -> list[str]:
    return DOLLAR_REF.findall(text)


def _capture_refs(text: str) -> list[str]:
    return CAPTURE_REF.findall(DOLLAR_REF.sub("", text))


def _match_operation(method: str, path: str) -> tuple[str, set[int]] | None:
    template = re.sub(r"\$\{[^}]*\}", "x", path.split("?", 1)[0])
    template = re.sub(r"\{[^}]+\}", "x", template)
    for op_method, pattern, operation_id, statuses in OPERATIONS:
        if op_method == method and pattern.match(template):
            return operation_id, statuses
    return None


def _expected_error_codes(expect: dict[str, Any]) -> list[str]:
    """期待する応答の中で、エラーコードとして書いた値を集める。"""
    codes: list[str] = []
    for path, cond in (expect.get("json") or {}).items():
        if not path.endswith("error_code"):
            continue
        if isinstance(cond, dict):
            for key in ("eq", "contains"):
                if isinstance(cond.get(key), str):
                    codes.append(cond[key])
            if isinstance(cond.get("contains_all"), list):
                codes.extend(c for c in cond["contains_all"] if isinstance(c, str))
        elif isinstance(cond, str):
            codes.append(cond)
    return codes


def _check_condition(path: str, cond: Any) -> None:
    assert JSON_PATH.match(path), f"JSONPath の形式が正しくありません: {path}"
    if not isinstance(cond, dict):
        return  # スカラーは eq の省略形
    assert cond, f"{path}: 条件が空です"
    assert set(cond) <= OPERATORS, f"{path}: 未知の演算子 {set(cond) - OPERATORS}"
    if "type" in cond:
        assert cond["type"] in JSON_TYPES, f"{path}: 未知の型 {cond['type']}"
    if "exists" in cond:
        assert isinstance(cond["exists"], bool)
    if "contains_all" in cond:
        assert isinstance(cond["contains_all"], list) and cond["contains_all"]


# ---- 全体 ----


def test_scenarios_are_found() -> None:
    assert SCENARIOS, "シナリオが 1 件もありません"
    assert (SCENARIO_DIR / "SCHEMA.md").exists()
    assert (SCENARIO_DIR / "README.md").exists()


def test_scenario_names_are_unique() -> None:
    names = [doc["name"] for _, doc in SCENARIOS]
    assert len(names) == len(set(names))


def test_all_operations_are_known_to_openapi() -> None:
    operation_ids = {op_id for _, _, op_id, _ in OPERATIONS}
    assert set(REQUIRED_CATEGORIES) == operation_ids
    assert len(operation_ids) == 38  # /health と、/v1 の 37 操作


# ---- シナリオごと ----


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_scenario_has_required_fields(file: str, doc: dict[str, Any]) -> None:
    assert isinstance(doc, dict)
    keys = set(doc)
    assert SCENARIO_KEYS <= keys <= SCENARIO_KEYS | OPTIONAL_SCENARIO_KEYS, (
        f"キーの過不足: {keys ^ SCENARIO_KEYS}"
    )
    assert doc.get("real_model", "skip") == "skip"
    assert isinstance(doc["name"], str) and re.fullmatch(r"[a-z0-9_]+", doc["name"])
    assert isinstance(doc["description"], str) and doc["description"]
    assert doc["operation"] in REQUIRED_CATEGORIES
    assert doc["category"] in CATEGORIES
    reqs = doc["requirements"]
    assert isinstance(reqs, list) and reqs
    assert all(isinstance(r, str) and REQUIREMENT_NUMBER.match(r) for r in reqs)
    assert isinstance(doc["steps"], list) and doc["steps"]
    if "[mock:" in json.dumps(doc, ensure_ascii=False):
        assert "mock" in doc["name"], "Mock_Model のしるしを使うシナリオは名前に mock を含める"


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_steps_are_well_formed(file: str, doc: dict[str, Any]) -> None:
    for step in doc["steps"]:
        assert set(step) <= STEP_KEYS and {"request", "expect"} <= set(step)
        request, expect = step["request"], step["expect"]
        assert set(request) <= REQUEST_KEYS and {"method", "path"} <= set(request)
        assert request["method"] in METHODS
        assert request["path"].startswith("/")
        assert set(expect) <= EXPECT_KEYS and isinstance(expect.get("status"), int)
        for path, cond in (expect.get("json") or {}).items():
            _check_condition(path, cond)
        for name, cond in (expect.get("headers") or {}).items():
            assert isinstance(name, str) and name
            assert isinstance(cond, dict) and set(cond) <= OPERATORS
        for name, source in (step.get("capture") or {}).items():
            assert re.fullmatch(r"[a-z_][a-z0-9_]*", name)
            if isinstance(source, dict):
                assert set(source) == {"count_of"}
                source = source["count_of"]
            assert isinstance(source, str) and JSON_PATH.match(source)


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_requests_and_statuses_match_openapi(file: str, doc: dict[str, Any]) -> None:
    for step in doc["steps"]:
        request = step["request"]
        matched = _match_operation(request["method"], request["path"])
        assert matched, f"OpenAPI にない操作です: {request['method']} {request['path']}"
        _, statuses = matched
        status = step["expect"]["status"]
        assert status in statuses, f"{request['method']} {request['path']} に {status} の定義がない"


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_scenario_operation_is_used_by_a_step(file: str, doc: dict[str, Any]) -> None:
    used = set()
    for step in doc["steps"]:
        matched = _match_operation(step["request"]["method"], step["request"]["path"])
        assert matched
        used.add(matched[0])
    assert doc["operation"] in used


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_error_codes_are_in_openapi_enum(file: str, doc: dict[str, Any]) -> None:
    for step in doc["steps"]:
        for code in _expected_error_codes(step["expect"]):
            assert code in ERROR_CODES, f"ErrorCode の列挙にない値: {code}"


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_error_responses_expect_error_code(file: str, doc: dict[str, Any]) -> None:
    for step in doc["steps"]:
        expect = step["expect"]
        if expect["status"] >= 400:
            assert _expected_error_codes(expect), "4xx と 5xx の期待には error_code を書く"


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_placeholders_and_captures_resolve(file: str, doc: dict[str, Any]) -> None:
    captured: set[str] = set()
    issued_keys: set[str] = set()
    for step in doc["steps"]:
        # このステップの request と expect が参照できるのは、前のステップの capture だけ
        for text in _strings(step["request"]) + _strings(step["expect"]):
            for ref in _dollar_refs(text):
                if ref.startswith("IDEMPOTENCY_KEY:"):
                    assert ref.split(":", 1)[1], "Idempotency-Key の名前が空です"
                else:
                    assert ref in ENV_NAMES, f"未知の置き換え: ${{{ref}}}"
            for ref in _capture_refs(text):
                assert ref in captured, f"前のステップにない capture の参照: {{{ref}}}"
        for text in _strings(step["request"].get("headers")):
            for ref in _dollar_refs(text):
                if ref.startswith("IDEMPOTENCY_KEY:"):
                    issued_keys.add(ref.split(":", 1)[1])
        reused = step.get("reuse_idempotency_key")
        if reused is not None:
            assert reused in issued_keys, f"採番されていない Idempotency-Key の再利用: {reused}"
            headers = step["request"].get("headers") or {}
            assert "Idempotency-Key" not in headers, (
                "再利用のステップはヘッダに Idempotency-Key を書かない（実行器が付ける）"
            )
        if step["expect"]["status"] < 400:
            assert "idempotency_key" not in _strings(step["request"].get("body")), (
                "Idempotency-Key は本文ではなくヘッダで渡す（廃止した項目の確認だけが本文に書ける）"
            )
        captured |= set(step.get("capture") or {})


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_authorization_header_uses_known_tokens(file: str, doc: dict[str, Any]) -> None:
    for step in doc["steps"]:
        auth = (step["request"].get("headers") or {}).get("Authorization")
        if auth is None:
            continue
        assert re.fullmatch(
            r"Bearer (\$\{(TOKEN|TOKEN_OTHER)\}|invalid-token-\$\{RANDOM_ID\})",
            auth,
        ), f"Authorization の書き方が正しくありません: {auth}"


# Owner と API_Client ごとのデータを持たない操作（一覧は設定の内容）
NO_CLIENT_DATA_OPERATIONS = {"listPlatforms", "listStylePresets"}


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_auth_failure_scenarios_check_auth_errors(file: str, doc: dict[str, Any]) -> None:
    """auth_failure は 401 と、データを持つ操作では別の API_Client から届かないことを確かめる。

    操作ごとの許可はない（要件 1.2）。認可の失敗は、別の API_Client（``TOKEN_OTHER``）が、
    ``TOKEN`` の API_Client のデータを読めない・書けない・消せないこととして確かめる。
    """
    if doc["category"] != "auth_failure":
        return
    if doc["steps"][0]["request"]["path"] == "/health":
        return
    statuses = {step["expect"]["status"] for step in doc["steps"]}
    assert 401 in statuses, "認証失敗の区分は 401 を確かめる"
    if doc["operation"] in NO_CLIENT_DATA_OPERATIONS:
        return
    others = [
        step
        for step in doc["steps"]
        if (step["request"].get("headers") or {}).get("Authorization") == "Bearer ${TOKEN_OTHER}"
        and _match_operation(step["request"]["method"], step["request"]["path"])[0]
        == doc["operation"]
    ]
    assert others, "別の API_Client（TOKEN_OTHER）からその操作を呼ぶステップがない"


@pytest.mark.parametrize(("file", "doc"), SCENARIOS, ids=SCENARIO_IDS)
def test_gateway_mark_is_on_every_401_step_of_auth_failure(file: str, doc: dict[str, Any]) -> None:
    """gateway: true は、認証失敗の区分で 401 を期待するステップだけに付く。"""
    for step in doc["steps"]:
        marked = step.get("gateway", False)
        assert isinstance(marked, bool)
        expected = doc["category"] == "auth_failure" and step["expect"]["status"] == 401
        assert marked == expected, f"gateway の印が合いません: {step['request']['path']}"


# ---- 網羅 ----


def test_every_operation_has_all_applicable_categories() -> None:
    covered: dict[str, set[str]] = {op: set() for op in REQUIRED_CATEGORIES}
    for _, doc in SCENARIOS:
        covered[doc["operation"]].add(doc["category"])
    missing = {
        op: sorted(required - covered[op])
        for op, required in REQUIRED_CATEGORIES.items()
        if required - covered[op]
    }
    assert not missing, f"区分が足りない操作: {missing}"


def test_create_generation_job_normal_covers_all_modes() -> None:
    modes: set[str] = set()
    for _, doc in SCENARIOS:
        if doc["operation"] == "createGenerationJob" and doc["category"] == "normal":
            for step in doc["steps"]:
                body = step["request"].get("body") or {}
                if (
                    "/generation-jobs" not in step["request"]["path"]
                    or "/regenerations" in step["request"]["path"]
                ):
                    continue
                if "draft_message" in body:
                    modes.add("proofread")
                elif "bullet_points" in body:
                    modes.add("from_bullets")
                elif "instruction" in body:
                    modes.add("generate")
    assert modes == {"generate", "from_bullets", "proofread"}


def test_idempotency_key_is_sent_in_the_header_by_generation_scenarios() -> None:
    """生成と再生成の再送のシナリオが、Idempotency-Key ヘッダで再送を確かめる。"""
    reused_operations = {
        doc["operation"]
        for _, doc in SCENARIOS
        if any(step.get("reuse_idempotency_key") for step in doc["steps"])
    }
    assert {"createGenerationJob", "createRegeneration"} <= reused_operations


def test_every_v1_scenario_request_has_owner_id_except_for_validation() -> None:
    """/v1 の操作のリクエストには owner_id が付く。付けないのは 400 を確かめるステップだけ。"""
    no_owner_ok = {"/v1/platforms", "/v1/style-presets"}
    for _, doc in SCENARIOS:
        for step in doc["steps"]:
            request = step["request"]
            path = request["path"]
            if not path.startswith("/v1/") or path in no_owner_ok or path.startswith("/v1/owners/"):
                continue
            if "owner_id=" in path:
                continue
            assert step["expect"]["status"] == 400, (
                f"owner_id がありません: {request['method']} {path}"
            )


def test_health_is_requested_without_authorization() -> None:
    health = [
        d for _, d in SCENARIOS if d["operation"] == "getHealth" and d["category"] == "normal"
    ]
    assert health
    for doc in health:
        for step in doc["steps"]:
            assert "Authorization" not in (step["request"].get("headers") or {})
            assert step["expect"]["status"] == 200


def test_extra_scenarios_from_task_are_present() -> None:
    """Mock_Model のしるし、冪等性の衝突、複数の検証エラーなどのシナリオがそろっている。"""
    codes_by_mark: dict[str, set[str]] = {mark: set() for mark in MOCK_MARKS}
    all_codes: set[str] = set()
    other_client_used = False
    multi_error = False
    for _, doc in SCENARIOS:
        for step in doc["steps"]:
            text = json.dumps(step["request"], ensure_ascii=False)
            codes = set(_expected_error_codes(step["expect"]))
            all_codes |= codes
            for mark in MOCK_MARKS:
                if mark in text:
                    codes_by_mark[mark] |= codes
            other_client_used |= "${TOKEN_OTHER}" in text
            for cond in (step["expect"].get("json") or {}).values():
                if isinstance(cond, dict) and cond.get("count_gte", 0) >= 2:
                    multi_error |= "errors" in json.dumps(step["expect"]["json"])
    for mark, code in MOCK_MARKS.items():
        assert code in codes_by_mark[mark], f"{mark} を使うステップが {code} を期待していません"
    assert {"idempotency_key_conflict", "not_found"} <= all_codes
    assert other_client_used
    assert multi_error
