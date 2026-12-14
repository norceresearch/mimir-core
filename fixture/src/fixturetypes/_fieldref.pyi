from __future__ import annotations
from typing import Any, Generic, TypeVar, overload

_T = TypeVar("_T")

class FieldRef(Generic[_T]):
    __name__: str
    @overload
    def __get__(self, instance: None, owner: type[Any] | None = ...) -> FieldRef[_T]: ...
    @overload
    def __get__(self, instance: object, owner: type[Any] | None = ...) -> _T: ...
