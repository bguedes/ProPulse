"""Turn a Pydantic JSON Schema into one a strict ``json_schema`` response format accepts.

Strict structured output requires every object to set ``additionalProperties: false`` and to
list every property in ``required``. A field the model may leave out is expressed instead as a
union with ``null``. :func:`strict_schema` makes that copy without touching its input, and
keeps ``$defs`` and ``$ref`` as they are, so references still resolve.

A ``null`` the model sends for a field Pydantic would have defaulted is removed again by
:func:`drop_defaulted_nulls` before the gateway validates the reply against the original model,
so the default applies. Nothing here parses model prose.
"""

import re
from collections.abc import Mapping
from typing import Final

from pydantic import BaseModel

NAME_LIMIT: Final = 64
NAME_FALLBACK: Final = "schema"
_NAME_UNSAFE: Final = re.compile(r"[^A-Za-z0-9_-]")
_NULL: Final = {"type": "null"}
_SCHEMA_LISTS: Final = ("anyOf", "oneOf", "allOf", "prefixItems")
_SCHEMA_MAPS: Final = ("properties", "$defs", "definitions", "patternProperties")
_SCHEMA_ONE: Final = ("items", "not", "additionalProperties")
_REF_PREFIXES: Final = ("#/$defs/", "#/definitions/")

type Schema = Mapping[str, object]


def schema_name(schema: type[BaseModel]) -> str:
    """The class name reduced to ``[A-Za-z0-9_-]{1,64}``, as ``json_schema.name`` requires."""
    name = _NAME_UNSAFE.sub("_", schema.__name__)[:NAME_LIMIT]
    return name or NAME_FALLBACK


def _is_map_object(node: Schema) -> bool:
    """A ``dict[str, X]`` field: its keys are data, so it keeps its value schema.

    ``dict[str, Any]`` is emitted as ``additionalProperties: true``: an open map, left as-is.
    """
    if "properties" in node:
        return False
    extra = node.get("additionalProperties")
    return extra is True or isinstance(extra, Mapping)


def _accepts_null(node: object) -> bool:
    if not isinstance(node, Mapping):
        return False
    kind = node.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    branches = node.get("anyOf")
    return isinstance(branches, list) and any(_accepts_null(branch) for branch in branches)


def _nullable(node: object) -> object:
    return node if _accepts_null(node) else {"anyOf": [node, dict(_NULL)]}


def _object(node: Schema) -> dict[str, object]:
    properties = node.get("properties")
    props: Schema = properties if isinstance(properties, Mapping) else {}
    required = node.get("required")
    kept = set(required) if isinstance(required, list) else set()
    strict: dict[str, object] = {**node, "required": list(props), "additionalProperties": False}
    if props:
        strict["properties"] = {
            name: sub if name in kept else _nullable(sub) for name, sub in props.items()
        }
    return strict


def strict_schema(schema: Schema) -> dict[str, object]:
    """A strict-compatible copy of ``schema``; the input is left unchanged.

    Every object gets ``additionalProperties: false`` and lists all its properties in
    ``required``; each property that was not required becomes a union with ``null``. A
    ``dict[str, X]`` map keeps its value schema, since its keys are not known in advance.
    """
    node: dict[str, object] = {}
    for key, value in schema.items():
        if key in _SCHEMA_MAPS and isinstance(value, Mapping):
            node[key] = {
                name: strict_schema(sub) if isinstance(sub, Mapping) else sub
                for name, sub in value.items()
            }
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            node[key] = [strict_schema(sub) if isinstance(sub, Mapping) else sub for sub in value]
        elif key in _SCHEMA_ONE and isinstance(value, Mapping):
            node[key] = strict_schema(value)
        else:
            node[key] = value
    is_object = node.get("type") == "object" or "properties" in node
    if is_object and not _is_map_object(node):
        return _object(node)
    return node


def _resolve(node: object, defs: Schema) -> Schema:
    """Follow a local ``$ref`` into ``defs``; anything else resolves to itself or ``{}``."""
    seen = 0
    while isinstance(node, Mapping) and isinstance(node.get("$ref"), str) and seen < len(defs) + 1:
        ref = str(node["$ref"])
        name = next((ref[len(p) :] for p in _REF_PREFIXES if ref.startswith(p)), None)
        node = defs.get(name, {}) if name is not None else {}
        seen += 1
    return node if isinstance(node, Mapping) else {}


def _matches(value: object, node: Schema) -> bool:
    if isinstance(value, dict):
        return node.get("type") == "object" or "properties" in node
    if isinstance(value, list):
        return node.get("type") == "array" or "items" in node
    return False


def _branch(value: object, node: Schema, defs: Schema) -> Schema:
    """The ``anyOf`` branch whose shape matches ``value``: an object for a dict, and so on."""
    branches = node.get("anyOf")
    if not isinstance(branches, list):
        return node
    for branch in branches:
        resolved = _resolve(branch, defs)
        if _matches(value, resolved):
            return resolved
    return node


def _drop(value: object, node: Schema, defs: Schema) -> object:
    node = _branch(value, _resolve(node, defs), defs)
    if isinstance(value, dict):
        properties = node.get("properties")
        props: Schema = properties if isinstance(properties, Mapping) else {}
        required = node.get("required")
        needed = set(required) if isinstance(required, list) else set()
        return {
            key: _drop(item, _resolve(props.get(key, {}), defs), defs)
            for key, item in value.items()
            if not (
                item is None
                and key in props
                and key not in needed
                and not _accepts_null(_resolve(props[key], defs))
            )
        }
    if isinstance(value, list):
        items = node.get("items")
        return [_drop(item, _resolve(items, defs), defs) for item in value]
    return value


def drop_defaulted_nulls(value: object, schema: Schema) -> object:
    """Remove each ``null`` sent for a field ``schema`` (the original) lets default instead.

    A key is dropped only when its value is ``null``, the original schema does not require
    it, and its own schema does not accept ``null``; everything else is kept as sent.
    """
    defs = schema.get("$defs")
    return _drop(value, schema, defs if isinstance(defs, Mapping) else {})
