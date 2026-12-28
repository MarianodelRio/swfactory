"""Runtime schema checker for `.factory/state/` JSON records against `swfactory.domain.records` TypedDicts."""

from __future__ import annotations

import functools
import types
from typing import Any, Literal, NotRequired, Required, Union, get_args, get_origin, get_type_hints, is_typeddict


def _unwrap_qualifier(tp: Any) -> Any:
    while get_origin(tp) in (NotRequired, Required):
        tp = get_args(tp)[0]
    return tp


@functools.cache
def _hints(record: type) -> dict[str, Any]:
    return get_type_hints(record, include_extras=True)


def check(value: Any, expected: Any, *, require_all: bool = False, path: str = "$") -> None:
    """Assert that `value` conforms to `expected` (TypedDict, list, dict, Literal, union, or scalar).

    Unknown keys and wrong types always fail. Missing `TypedDict.__required_keys__` fail only when
    `require_all=True` (partial records built by unit tests omit unrelated required fields).
    """
    expected = _unwrap_qualifier(expected)
    if expected is Any:
        return
    if expected is type(None):
        if value is not None:
            raise AssertionError(f"{path}: expected None, got {type(value).__name__} ({value!r})")
        return

    origin = get_origin(expected)
    if origin in (Union, types.UnionType):
        arms = get_args(expected)
        if value is not None:
            arms = tuple(arm for arm in arms if arm is not type(None))
        if len(arms) == 1:
            check(value, arms[0], require_all=require_all, path=path)
            return
        for arm in arms:
            try:
                check(value, arm, require_all=require_all, path=path)
                return
            except AssertionError:
                pass
        raise AssertionError(f"{path}: expected {expected}, got {type(value).__name__} ({value!r})")

    if origin is Literal:
        args = get_args(expected)
        if not any(type(value) is type(arg) and value == arg for arg in args):
            raise AssertionError(f"{path}: expected one of {args!r}, got {value!r}")
        return

    if origin is list:
        if not isinstance(value, list):
            raise AssertionError(f"{path}: expected list, got {type(value).__name__} ({value!r})")
        (item_type,) = get_args(expected)
        for idx, item in enumerate(value):
            check(item, item_type, require_all=require_all, path=f"{path}[{idx}]")
        return

    if origin is dict:
        if not isinstance(value, dict):
            raise AssertionError(f"{path}: expected dict, got {type(value).__name__} ({value!r})")
        key_type, val_type = get_args(expected)
        for k, v in value.items():
            check(k, key_type, require_all=require_all, path=f"{path}.<key {k!r}>")
            check(v, val_type, require_all=require_all, path=f"{path}[{k!r}]")
        return

    if is_typeddict(expected):
        if not isinstance(value, dict):
            raise AssertionError(f"{path}: expected {expected.__name__} dict, got {type(value).__name__} ({value!r})")
        hints = _hints(expected)
        extra = set(value) - set(hints)
        if extra:
            raise AssertionError(f"{path}: unexpected keys {sorted(extra)} for {expected.__name__}")
        if require_all:
            missing = set(expected.__required_keys__) - set(value)
            if missing:
                raise AssertionError(f"{path}: missing required keys {sorted(missing)} for {expected.__name__}")
        for k, v in value.items():
            check(v, hints[k], require_all=require_all, path=f"{path}.{k}")
        return

    if expected is int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise AssertionError(f"{path}: expected int, got {type(value).__name__} ({value!r})")
        return

    if not isinstance(value, expected):
        raise AssertionError(f"{path}: expected {expected.__name__}, got {type(value).__name__} ({value!r})")
