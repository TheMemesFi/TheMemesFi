#!/usr/bin/env python3
"""Small offline JSON-Schema validator for closed release artifacts.

Only the Draft 2020-12 keywords used by the checked-in mETF schemas are
implemented. Unsupported keywords never silently weaken validation.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Dict, Mapping, Sequence, Tuple


class JsonSchemaError(ValueError):
    pass


SUPPORTED_KEYWORDS = {
    "$schema",
    "$id",
    "$ref",
    "$defs",
    "title",
    "description",
    "type",
    "const",
    "enum",
    "required",
    "properties",
    "additionalProperties",
    "items",
    "prefixItems",
    "minItems",
    "maxItems",
    "uniqueItems",
    "contains",
    "minContains",
    "maxContains",
    "allOf",
    "oneOf",
    "if",
    "then",
    "else",
    "minLength",
    "maxLength",
    "pattern",
    "format",
    "minimum",
    "maximum",
}


def _strict_object(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise JsonSchemaError("duplicate JSON key: {}".format(key))
        value[key] = item
    return value


def load_json(path: Path, label: str) -> Any:
    if path.is_symlink() or not path.is_file():
        raise JsonSchemaError("{} is missing or symlinked".format(label))
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                JsonSchemaError("{} contains non-finite {}".format(label, value))
            ),
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise JsonSchemaError("{} is not strict UTF-8 JSON".format(label)) from exc


def _type_matches(value: Any, expected: str) -> bool:
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }.get(expected, False)


def _pointer(document: Any, fragment: str) -> Any:
    if not fragment:
        return document
    if not fragment.startswith("/"):
        raise JsonSchemaError("unsupported JSON pointer fragment")
    value = document
    for encoded in fragment[1:].split("/"):
        token = encoded.replace("~1", "/").replace("~0", "~")
        if not isinstance(value, Mapping) or token not in value:
            raise JsonSchemaError("broken JSON-Schema reference")
        value = value[token]
    return value


class _Registry:
    def __init__(self) -> None:
        self.documents: Dict[Path, Mapping[str, Any]] = {}

    def document(self, path: Path) -> Mapping[str, Any]:
        path = path.resolve()
        if path not in self.documents:
            value = load_json(path, "JSON schema")
            if not isinstance(value, Mapping):
                raise JsonSchemaError("JSON schema root must be an object")
            self.documents[path] = value
        return self.documents[path]

    def resolve(self, reference: str, current: Path) -> Tuple[Mapping[str, Any], Path]:
        if not isinstance(reference, str) or "://" in reference:
            raise JsonSchemaError("remote or malformed JSON-Schema reference")
        target_raw, separator, fragment = reference.partition("#")
        target_path = current if not target_raw else (current.parent / target_raw).resolve()
        target_document = self.document(target_path)
        target = _pointer(target_document, fragment if separator else "")
        if not isinstance(target, Mapping):
            raise JsonSchemaError("JSON-Schema reference does not resolve to an object")
        return target, target_path


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _validate(
    value: Any,
    schema: Mapping[str, Any],
    schema_path: Path,
    registry: _Registry,
    path: str,
) -> None:
    unsupported = set(schema) - SUPPORTED_KEYWORDS
    if unsupported:
        raise JsonSchemaError(
            "unsupported JSON-Schema keywords at {}: {}".format(path, sorted(unsupported))
        )
    if "$ref" in schema:
        target, target_path = registry.resolve(str(schema["$ref"]), schema_path)
        _validate(value, target, target_path, registry, path)
    all_of = schema.get("allOf")
    if all_of is not None:
        if not isinstance(all_of, list) or not all_of:
            raise JsonSchemaError("schema allOf is malformed at {}".format(path))
        for child in all_of:
            if not isinstance(child, Mapping):
                raise JsonSchemaError("schema allOf item is malformed at {}".format(path))
            _validate(value, child, schema_path, registry, path)
    one_of = schema.get("oneOf")
    if one_of is not None:
        if not isinstance(one_of, list) or not one_of:
            raise JsonSchemaError("schema oneOf is malformed at {}".format(path))
        matches = 0
        for child in one_of:
            if not isinstance(child, Mapping):
                raise JsonSchemaError("schema oneOf item is malformed at {}".format(path))
            try:
                _validate(value, child, schema_path, registry, path)
            except JsonSchemaError:
                continue
            matches += 1
        if matches != 1:
            raise JsonSchemaError("schema oneOf mismatch at {}".format(path))
    condition = schema.get("if")
    if condition is not None:
        if not isinstance(condition, Mapping):
            raise JsonSchemaError("schema if is malformed at {}".format(path))
        try:
            _validate(value, condition, schema_path, registry, path)
            matched = True
        except JsonSchemaError:
            matched = False
        branch_name = "then" if matched else "else"
        branch = schema.get(branch_name)
        if branch is not None:
            if not isinstance(branch, Mapping):
                raise JsonSchemaError("schema {} is malformed at {}".format(branch_name, path))
            _validate(value, branch, schema_path, registry, path)
    if "const" in schema and value != schema["const"]:
        raise JsonSchemaError("schema const mismatch at {}".format(path))
    if "enum" in schema and value not in schema["enum"]:
        raise JsonSchemaError("schema enum mismatch at {}".format(path))
    expected = schema.get("type")
    if expected is not None:
        expected_types = [expected] if isinstance(expected, str) else expected
        if (
            not isinstance(expected_types, list)
            or not expected_types
            or any(not isinstance(item, str) for item in expected_types)
            or not any(_type_matches(value, item) for item in expected_types)
        ):
            raise JsonSchemaError("schema type mismatch at {}".format(path))

    if isinstance(value, dict):
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        if not isinstance(required, list) or not isinstance(properties, Mapping):
            raise JsonSchemaError("invalid object schema at {}".format(path))
        missing = [key for key in required if key not in value]
        if missing:
            raise JsonSchemaError("schema missing {} at {}".format(", ".join(missing), path))
        extras = set(value) - set(properties)
        additional = schema.get("additionalProperties", True)
        if additional is False and extras:
            raise JsonSchemaError("schema extra keys {} at {}".format(sorted(extras), path))
        if isinstance(additional, Mapping):
            for key in extras:
                _validate(value[key], additional, schema_path, registry, "{}.{}".format(path, key))
        for key, child_value in value.items():
            child_schema = properties.get(key)
            if isinstance(child_schema, Mapping):
                _validate(
                    child_value,
                    child_schema,
                    schema_path,
                    registry,
                    "{}.{}".format(path, key),
                )
    elif isinstance(value, list):
        minimum = int(schema.get("minItems", 0))
        maximum = int(schema.get("maxItems", len(value)))
        if len(value) < minimum or len(value) > maximum:
            raise JsonSchemaError("schema item count mismatch at {}".format(path))
        if schema.get("uniqueItems") is True:
            canonical = [_canonical(item) for item in value]
            if len(canonical) != len(set(canonical)):
                raise JsonSchemaError("schema uniqueItems mismatch at {}".format(path))
        prefix = schema.get("prefixItems", [])
        if not isinstance(prefix, list):
            raise JsonSchemaError("schema prefixItems is malformed at {}".format(path))
        for index, child_schema in enumerate(prefix[: len(value)]):
            if not isinstance(child_schema, Mapping):
                raise JsonSchemaError("schema prefix item is malformed at {}".format(path))
            _validate(value[index], child_schema, schema_path, registry, "{}[{}]".format(path, index))
        items = schema.get("items")
        for index in range(len(prefix), len(value)):
            if items is False:
                raise JsonSchemaError("schema disallows extra array items at {}".format(path))
            if isinstance(items, Mapping):
                _validate(value[index], items, schema_path, registry, "{}[{}]".format(path, index))
        if "contains" in schema:
            contains = schema["contains"]
            if not isinstance(contains, Mapping):
                raise JsonSchemaError("schema contains is malformed at {}".format(path))
            matches = 0
            for index, item in enumerate(value):
                try:
                    _validate(item, contains, schema_path, registry, "{}[{}]".format(path, index))
                except JsonSchemaError:
                    continue
                matches += 1
            if matches < int(schema.get("minContains", 1)) or (
                "maxContains" in schema and matches > int(schema["maxContains"])
            ):
                raise JsonSchemaError("schema contains mismatch at {}".format(path))
    elif isinstance(value, str):
        if len(value) < int(schema.get("minLength", 0)) or (
            "maxLength" in schema and len(value) > int(schema["maxLength"])
        ):
            raise JsonSchemaError("schema string length mismatch at {}".format(path))
        pattern = schema.get("pattern")
        if pattern is not None and (not isinstance(pattern, str) or re.search(pattern, value) is None):
            raise JsonSchemaError("schema pattern mismatch at {}".format(path))
        value_format = schema.get("format")
        if value_format is not None:
            if value_format != "date-time":
                raise JsonSchemaError("unsupported schema format at {}".format(path))
            try:
                parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            except ValueError as exc:
                raise JsonSchemaError("schema date-time mismatch at {}".format(path)) from exc
            if parsed.tzinfo is None:
                raise JsonSchemaError("schema date-time lacks timezone at {}".format(path))
    elif isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < int(schema["minimum"]):
            raise JsonSchemaError("schema minimum mismatch at {}".format(path))
        if "maximum" in schema and value > int(schema["maximum"]):
            raise JsonSchemaError("schema maximum mismatch at {}".format(path))


def validate_json_schema(value: Any, schema_path: Path) -> None:
    registry = _Registry()
    resolved = schema_path.resolve()
    _validate(value, registry.document(resolved), resolved, registry, "$")
