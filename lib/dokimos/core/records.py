"""Decode an agent's `--record` JSON. Errors name only schema fields and positions, never the input."""

import json
import re
from collections.abc import Mapping
from functools import cache
from types import NoneType, UnionType
from typing import Literal, NamedTuple, TypeAliasType, Union, get_args, get_origin

import msgspec

from dokimos.core import SettingsError
from dokimos.core.sanitize import printable

type Supplied = Mapping[object, Mapping[str, str]]
"""The fields Dokimos fills in each record model, with the reason to give a caller who sends one."""
SUPPLIED = "Dokimos supplies this field."


def _choices(annotation: object) -> list[str]:
    parts = get_args(annotation) if get_origin(annotation) in (Union, UnionType) else (annotation,)
    return [str(v) for part in parts if get_origin(part) is Literal for v in get_args(part) if v]


def _expected(annotation: object) -> str:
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


@cache
def field_types(model: object) -> dict[str, object]:
    """Each field of a record model with its type, leaving out an optional None."""
    if not (isinstance(model, type) and issubclass(model, msgspec.Struct)):
        return {}
    types = {field.name: field.type for field in msgspec.structs.fields(model)}
    return {name: get_args(t)[0] if NoneType in get_args(t) else t for name, t in types.items()}


def _location(model: object, data: object, path: str) -> tuple[str, object, object]:
    label = ""
    for part in re.findall(r"\.\w+|\[[0-9]{1,5}\]|\[\.\.\.\]", path):
        if part.startswith("."):
            model = field_types(model).get(part[1:])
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


class _Details(NamedTuple):
    path: str
    model: object
    value: object
    unknown: bool
    missing: str


def _details(error: msgspec.ValidationError, model: object, data: object) -> _Details:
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
    return _Details(*_location(model, data, path), unknown, missing[1] if missing else "")


def _fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for i, (key, value) in enumerate(pairs, 1):
        if key in result:
            raise SettingsError(f"Duplicate JSON field #{i} in its object. Supply each field once.")
        if not printable(key):
            raise SettingsError(f"Invalid JSON field #{i} in its object. Use a printable field name.")
        result[key] = value
    return result


def load(record: str, limit: int) -> object:
    """Parse JSON of at most `limit` bytes with unique, printable field names."""
    try:
        if len(record.encode()) > limit:
            raise SettingsError(f"Shorten --record to at most {limit} bytes.")
        return json.loads(record, object_pairs_hook=_fields)
    except SettingsError:
        raise
    except json.JSONDecodeError as exc:
        place = f"line {exc.lineno}, column {exc.colno}"
        raise SettingsError(f"Invalid --record JSON at {place}. Supply one valid JSON value.") from None
    except (ValueError, RecursionError):
        raise SettingsError("Invalid --record. Supply one valid JSON value.") from None


def _refuse(model: object, data: object, path: str, supplied: Supplied) -> None:
    """Refuse a passed field that Dokimos supplies, whatever its value and at any depth."""
    if get_origin(model) in (list, tuple) and isinstance(data, list):
        for index, item in enumerate(data):
            _refuse(get_args(model)[0], item, f"{path}[{index}]", supplied)
    elif get_origin(model) is dict and isinstance(data, dict):
        for item in data.values():
            _refuse(get_args(model)[1], item, f"{path}[...]", supplied)
    elif isinstance(data, dict):
        for name, kind in field_types(model).items():
            if name in data:
                here = f"{path}.{name}"
                if reason := supplied.get(model, {}).get(name):
                    raise SettingsError(f"Omit {here.lstrip('.')}. {reason}")
                _refuse(kind, data[name], here, supplied)


def _unknown(issue: _Details, place: str, supplied: Supplied) -> SettingsError:
    """Give the unknown field's position and the fields a caller may supply. Never repeat its name."""
    config = getattr(issue.model, "__struct_config__", None)
    names = [config.tag_field] if config and config.tag_field and not issue.path else []
    names += [name for name in field_types(issue.model) if name not in supplied.get(issue.model, {})]
    use = f"Use only {', '.join(names) or 'documented fields'}."
    for index, key in enumerate(issue.value if isinstance(issue.value, dict) else (), 1):
        if key not in names:
            return SettingsError(f"Remove unknown field #{index} from {place}. {use}")
    return SettingsError(f"Remove the unknown field from {place}. {use}")


def _invalid(issue: _Details, root: str, supplied: Supplied) -> SettingsError:
    place = root + issue.path if root else issue.path.lstrip(".") or "the JSON"
    if issue.unknown:
        return _unknown(issue, place, supplied)
    if issue.missing and (field := field_types(issue.model).get(issue.missing)):
        return SettingsError(f"{place}.{issue.missing} is required. Supply {_expected(field)}.")
    where = place if root else f"--record at {place}"
    return SettingsError(f"Invalid {where}. Supply {_expected(issue.model)}.")


def decode[T](data: object, model: type[T], supplied: Supplied, root: str = "") -> T:
    """Convert loaded JSON, refusing fields that Dokimos supplies. `root` names the record in errors."""
    _refuse(model, data, root, supplied)
    try:
        return msgspec.convert(data, type=model)
    except msgspec.ValidationError as exc:
        if isinstance(exc.__cause__, SettingsError):
            raise exc.__cause__ from None
        raise _invalid(_details(exc, model, data), root, supplied) from None
