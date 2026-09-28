"""The strict ``json_schema`` transform: a pure copy every strict response format accepts."""

import copy
import json
from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel

from propulse.adapters.llm.strict_schema import (
    NAME_LIMIT,
    drop_defaulted_nulls,
    schema_name,
    strict_schema,
)
from propulse.domain.cv import CvDocument


class Address(BaseModel):
    city: str
    zip_code: str | None = None


class Person(BaseModel):
    name: str
    nickname: str = ""
    address: Address
    previous: list[Address] = []
    tags: dict[str, int] = {}


class Page[T](BaseModel):
    items: list[T]
    cursor: str | None = None


def _objects(node: object) -> Iterator[Mapping[str, object]]:
    """Every object schema under ``node``, maps (``dict[str, X]``) excluded."""
    if isinstance(node, Mapping):
        if "properties" in node:
            yield node
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _objects(value)


def _assert_strict(schema: Mapping[str, object]) -> None:
    found = list(_objects(schema))
    assert found
    for node in found:
        properties = node["properties"]
        assert isinstance(properties, Mapping)
        assert node["additionalProperties"] is False
        assert node["required"] == list(properties)


def _resolves(schema: Mapping[str, object]) -> None:
    defs = schema.get("$defs", {})
    assert isinstance(defs, Mapping)
    refs = [m for m in json.dumps(schema).split('"$ref": "')[1:]]
    for ref in refs:
        name = ref.split('"')[0].removeprefix("#/$defs/")
        assert name in defs


def test_a_nested_model_is_strict_at_every_level_and_refs_resolve() -> None:
    schema = strict_schema(Person.model_json_schema())

    _assert_strict(schema)
    _resolves(schema)
    assert schema["$defs"]["Address"]["additionalProperties"] is False  # type: ignore[index]


def test_an_optional_field_is_required_and_nullable() -> None:
    schema = strict_schema(Person.model_json_schema())
    properties = schema["properties"]
    assert isinstance(properties, Mapping)

    assert properties["name"] == {"title": "Name", "type": "string"}
    assert properties["nickname"] == {
        "anyOf": [{"default": "", "title": "Nickname", "type": "string"}, {"type": "null"}]
    }
    address = schema["$defs"]["Address"]["properties"]  # type: ignore[index]
    zip_code = address["zip_code"]
    assert zip_code["anyOf"].count({"type": "null"}) == 1  # already nullable: not wrapped again


def test_a_list_of_objects_points_at_a_strict_definition() -> None:
    schema = strict_schema(Person.model_json_schema())
    previous = schema["properties"]["previous"]  # type: ignore[index]

    [array, null] = previous["anyOf"]
    assert null == {"type": "null"}
    assert array["items"] == {"$ref": "#/$defs/Address"}


def test_a_map_keeps_its_value_schema() -> None:
    schema = strict_schema(Person.model_json_schema())
    [tags, _] = schema["properties"]["tags"]["anyOf"]  # type: ignore[index]

    assert tags["additionalProperties"] == {"type": "integer"}


class Loose(BaseModel):
    extra: dict[str, Any]


def test_an_open_map_is_left_open() -> None:
    schema = strict_schema(Loose.model_json_schema())
    extra = schema["properties"]["extra"]  # type: ignore[index]

    assert extra["additionalProperties"] is True
    assert "required" not in extra


def test_the_input_is_left_unchanged() -> None:
    original = CvDocument.model_json_schema()
    before = copy.deepcopy(original)

    strict_schema(original)

    assert original == before


def test_a_generic_name_is_sanitised() -> None:
    assert Page[Address].__name__ == "Page[Address]"
    assert schema_name(Page[Address]) == "Page_Address_"
    _assert_strict(strict_schema(Page[Address].model_json_schema()))


def test_a_long_name_is_cut_to_the_limit() -> None:
    long = type("X" * 80, (BaseModel,), {"__annotations__": {"a": int}})

    assert schema_name(long) == "X" * NAME_LIMIT


def test_the_cv_document_is_strict() -> None:
    schema = strict_schema(CvDocument.model_json_schema())

    _assert_strict(schema)
    _resolves(schema)
    assert set(schema["$defs"]) == {  # type: ignore[arg-type]
        "CvHeader",
        "ExperienceEntry",
        "CredentialEntry",
        "LanguageEntry",
    }
    assert schema_name(CvDocument) == "CvDocument"


def test_nulls_for_defaulted_cv_fields_are_dropped_and_validate() -> None:
    reply = {
        "header": {"name": "Bruno", "headline": None, "contacts": None},
        "summary": None,
        "experience": [{"employer": "ACME", "role": "Architect", "bullets": None}],
        "education": [],
        "certifications": [],
        "languages": [{"name": "German", "level": None}],
    }

    cleaned = drop_defaulted_nulls(reply, CvDocument.model_json_schema())

    document = CvDocument.model_validate(cleaned)
    assert document.header.headline == ""
    assert document.experience[0].bullets == ()
    assert document.languages[0].level == ""
    assert reply["summary"] is None  # the input is left unchanged


def test_a_null_for_a_required_or_nullable_field_is_kept() -> None:
    reply = {"name": None, "address": {"city": "Frankfurt", "zip_code": None}}

    cleaned = drop_defaulted_nulls(reply, Person.model_json_schema())

    assert cleaned == reply
