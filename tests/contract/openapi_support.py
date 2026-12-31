"""OpenAPI 契約テストの共通部品（定義の読み込み、応答の検証、後方互換性の比較）。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from openapi_schema_validator import OAS30Validator

ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = ROOT / "openapi" / "message-api-v1.yaml"
BASELINE_PATH = Path(__file__).resolve().parent / "snapshots" / "message-api-v1.baseline.yaml"


def load_spec(path: Path = SPEC_PATH) -> dict[str, Any]:
    result: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return result


def resolve_ref(spec: Mapping[str, Any], node: Any) -> Any:
    """``$ref`` を辿って実体を返す（参照が連なっていても最後まで辿る）。"""
    while isinstance(node, dict) and "$ref" in node:
        target: Any = spec
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def validate_against(
    spec: Mapping[str, Any], schema: Mapping[str, Any], instance: Any
) -> list[str]:
    """OpenAPI 3.0 のスキーマに対する違反の一覧を返す（空なら適合）。"""
    root = {"components": spec["components"], **schema}
    validator = OAS30Validator(root)
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in validator.iter_errors(instance)
    ]


def _match_path(spec: Mapping[str, Any], method: str, path: str) -> tuple[str, Mapping[str, Any]]:
    """実際のパスに対応する OpenAPI のパスと操作を探す。"""
    parts = path.strip("/").split("/")
    for template, item in spec["paths"].items():
        t_parts = template.strip("/").split("/")
        if len(t_parts) != len(parts):
            continue
        if all(t.startswith("{") or t == p for t, p in zip(t_parts, parts, strict=True)):
            operation = item.get(method.lower())
            if operation is not None:
                return template, operation
    raise AssertionError(f"OpenAPI に操作がない: {method} {path}")


def check_response(
    spec: Mapping[str, Any],
    method: str,
    path: str,
    status: int,
    body: Any,
    headers: Mapping[str, Any] | None = None,
) -> list[str]:
    """実際の応答が OpenAPI の定義に一致するかを調べ、違反の一覧を返す。"""
    _, operation = _match_path(spec, method, path)
    response = operation["responses"].get(str(status))
    if response is None:
        return [f"定義にないステータス: {status}"]
    response = resolve_ref(spec, response)
    problems: list[str] = []
    content = response.get("content", {}).get("application/json")
    if content is None:
        return [] if body in (None, "") else ["本文は定義にない"]
    problems += validate_against(spec, content["schema"], body)
    for name, definition in response.get("headers", {}).items():
        required = name.lower() in {k.lower() for k in (headers or {})}
        if (
            status == 429
            and isinstance(body, dict)
            and body.get("error_code") == "rate_limit_exceeded"
        ):
            if not required:
                problems.append(f"ヘッダがない: {name}")
        if required:
            actual = next(v for k, v in (headers or {}).items() if k.lower() == name.lower())
            value = actual[0] if isinstance(actual, list) else actual
            schema = resolve_ref(spec, definition)["schema"]
            instance: Any = int(value) if schema.get("type") == "integer" else value
            problems += validate_against(spec, schema, instance)
    return problems


# ---- 同一メジャーバージョン内は追加のみ ----

REQUEST_ROOTS = (
    "GenerationRequest",
    "RegenerationRequest",
    "ProjectCreate",
    "ProjectUpdate",
    "EventCreate",
    "EventUpdate",
    "InfoPut",
    "DocumentCreate",
    "DocumentUpdate",
)


def _refs(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if (
                key == "$ref"
                and isinstance(value, str)
                and value.startswith("#/components/schemas/")
            ):
                found.add(value.rsplit("/", 1)[1])
            else:
                found |= _refs(value)
    elif isinstance(node, list):
        for value in node:
            found |= _refs(value)
    return found


def request_schema_names(spec: Mapping[str, Any]) -> set[str]:
    """リクエストの入力として使うスキーマの名前（到達できるものすべて）。"""
    schemas = spec["components"]["schemas"]
    seen: set[str] = set()
    todo = list(REQUEST_ROOTS)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo.extend(_refs(schemas[name]) - seen)
    return seen


def _compare_schema(base: Any, cur: Any, where: str, *, is_request: bool, out: list[str]) -> None:
    """基準のスキーマ ``base`` に対し、``cur`` が追加だけの変更かを調べる。"""
    if not isinstance(base, dict):
        return
    if not isinstance(cur, dict):
        out.append(f"{where}: スキーマの形が変わった")
        return
    if "$ref" in base or "$ref" in cur:
        if base.get("$ref") != cur.get("$ref"):
            out.append(f"{where}: 参照先が変わった")
        return
    if "type" in base and base.get("type") != cur.get("type"):
        out.append(f"{where}: type が変わった")
    if "format" in base and base.get("format") != cur.get("format"):
        out.append(f"{where}: format が変わった")
    if "enum" in base and not set(base["enum"]) <= set(cur.get("enum", [])):
        out.append(f"{where}: enum の値が減った")
    if base.get("nullable") and not cur.get("nullable"):
        out.append(f"{where}: nullable が外れた")
    base_required, cur_required = set(base.get("required", [])), set(cur.get("required", []))
    if is_request and not cur_required <= base_required:
        out.append(
            f"{where}: リクエストに必須の項目が増えた: {sorted(cur_required - base_required)}"
        )
    if not is_request and not base_required <= cur_required:
        out.append(f"{where}: 応答の必須の項目が減った: {sorted(base_required - cur_required)}")
    # 値の範囲: リクエストは緩める方向だけ、応答は保証を弱めない
    for key, is_lower_bound in (
        ("minLength", True),
        ("minimum", True),
        ("minItems", True),
        ("maxLength", False),
        ("maximum", False),
        ("maxItems", False),
    ):
        if key not in base:
            continue
        value = cur.get(key)
        # 下限は小さく、上限は大きくするのがリクエストの緩和。応答は逆向きが強化。
        loosened = value is None or (value <= base[key] if is_lower_bound else value >= base[key])
        tightened = value is not None and (
            value >= base[key] if is_lower_bound else value <= base[key]
        )
        if (is_request and not loosened) or (not is_request and not tightened):
            out.append(f"{where}: {key} が {base[key]} から {value} になった")
    for name, sub in base.get("properties", {}).items():
        if name not in cur.get("properties", {}):
            out.append(f"{where}: 項目 {name} が消えた")
        else:
            _compare_schema(
                sub, cur["properties"][name], f"{where}.{name}", is_request=is_request, out=out
            )
    if "items" in base:
        _compare_schema(
            base["items"], cur.get("items"), f"{where}[]", is_request=is_request, out=out
        )
    for key in ("allOf",):
        if key in base:
            for i, sub in enumerate(base[key]):
                cur_list = cur.get(key, [])
                if i >= len(cur_list):
                    out.append(f"{where}: {key}[{i}] が消えた")
                else:
                    _compare_schema(
                        sub, cur_list[i], f"{where}.{key}[{i}]", is_request=is_request, out=out
                    )


def breaking_changes(baseline: Mapping[str, Any], current: Mapping[str, Any]) -> list[str]:
    """基準の定義から見て、現在の定義が追加以外の変更を含む箇所の一覧を返す。"""
    out: list[str] = []
    if (
        str(baseline["info"]["version"]).split(".")[0]
        != str(current["info"]["version"]).split(".")[0]
    ):
        out.append("メジャーバージョンが変わった（このテストの対象外）")
        return out
    request_names = request_schema_names(baseline)
    for path, item in baseline["paths"].items():
        for method, operation in item.items():
            where = f"{method.upper()} {path}"
            cur_op = current["paths"].get(path, {}).get(method)
            if cur_op is None:
                out.append(f"{where}: 操作が消えた")
                continue
            if operation.get("operationId") != cur_op.get("operationId"):
                out.append(f"{where}: operationId が変わった")
            for status in operation["responses"]:
                if status not in cur_op["responses"]:
                    out.append(f"{where}: 応答 {status} が消えた")
                    continue
                base_resp = resolve_ref(baseline, operation["responses"][status])
                cur_resp = resolve_ref(current, cur_op["responses"][status])
                for header in base_resp.get("headers", {}):
                    if header not in cur_resp.get("headers", {}):
                        out.append(f"{where} {status}: ヘッダ {header} が消えた")
            base_params = {
                (p["name"], p["in"])
                for p in (resolve_ref(baseline, q) for q in operation.get("parameters", []))
            }
            cur_params = {
                (p["name"], p["in"]): p
                for p in (resolve_ref(current, q) for q in cur_op.get("parameters", []))
            }
            for key in base_params:
                if key not in cur_params:
                    out.append(f"{where}: パラメータ {key[0]} が消えた")
            base_names = {k for k in base_params}
            for key, param in cur_params.items():
                if key not in base_names and param.get("required"):
                    out.append(f"{where}: 必須のパラメータ {key[0]} が増えた")
            if operation.get("security") != cur_op.get("security"):
                out.append(f"{where}: 認証の要件が変わった")
    for name, schema in baseline["components"]["schemas"].items():
        if name not in current["components"]["schemas"]:
            out.append(f"スキーマ {name} が消えた")
            continue
        _compare_schema(
            schema,
            current["components"]["schemas"][name],
            name,
            is_request=name in request_names,
            out=out,
        )
    return out
