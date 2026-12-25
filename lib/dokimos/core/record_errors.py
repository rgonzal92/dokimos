"""Interpret record validation errors using only schema fields and positions."""

import re
from functools import cache
from types import NoneType, UnionType
from typing import Literal, NamedTuple, TypeAliasType, Union, get_args, get_origin

import msgspec

schema_fields = cache(msgspec.structs.fields)


def _choices(annotation: object) -> list[str]:
    parts = get_args(annotation) if get_origin(annotation) in (Union, UnionType) else (annotation,)
    return [str(v) for part in parts if get_origin(part) is Literal for v in get_args(part) if v]


def expected(annotation: object) -> str:
    if isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    origin = get_origin(annotation)
    if choices := _choices(annotation):
        return "one of " + ", ".join(choices)
    if origin in (list, tuple):
        size = len(get_args(annotation))
        if origin is tuple and Ellipsis not in get_args(annotation):
            return f"an array of length {size}"
        return "an array"
    names: dict[object, str] = {int: "an integer", str: "a string", bool: "true or false"}
    return names.get(annotation, "an object")


def expected_value(model: object, path: str) -> str:
    """Say what belongs at the position of a msgspec error, without repeating the input."""
    return expected(_location(model, None, path)[1])


def field_type(model: object, name: str) -> object:
    if isinstance(model, type) and issubclass(model, msgspec.Struct):
        for field in schema_fields(model):
            if field.name == name:
                optional = NoneType in get_args(field.type)
                return get_args(field.type)[0] if optional else field.type
    return None


def _location(model: object, data: object, path: str) -> tuple[str, object, object]:
    label = ""
    for part in re.findall(r"\.\w+|\[[0-9]{1,5}\]|\[\.\.\.\]", path):
        if part.startswith("."):
            model = field_type(model, part[1:])
            if model is None:
                break
            data = data.get(part[1:]) if isinstance(data, dict) else None
        elif part == "[...]" and get_origin(model) is dict:
            model = get_args(model)[1]
            data = None
        elif get_origin(model) in (list, tuple) and part != "[...]":
            index = int(part[1:-1])
            model = get_args(model)[0]
            data = data[index] if isinstance(data, list) and index < len(data) else None
        else:
            break
        label += part
    return label, model, data


class Details(NamedTuple):
    path: str
    model: object
    value: object
    unknown: bool
    missing: str


def details(error: msgspec.ValidationError, model: object, data: object) -> Details:
    message, sep, path = str(error).rpartition(" - at `$")
    if not sep:
        message, path = path, ""
    missing = re.fullmatch(r"Object missing required field `(\w+)`", message)
    prefix = "Object contains unknown field `"
    unknown = message.startswith(prefix)
    if unknown and path:
        key = str(error).removeprefix(prefix).removesuffix("`")
        if data is None or (isinstance(data, dict) and key in data):
            path = ""
    return Details(*_location(model, data, path), unknown, missing[1] if missing else "")
