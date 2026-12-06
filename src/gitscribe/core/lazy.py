"""Deferred heavy imports (hardline 6: nothing heavy loads at CLI import).

`Lazy` stands in for a module-level object (prompt template, output parser)
whose construction needs langchain_core. It is built on first use and then
behaves like the real object for attribute access and `|` composition, so call
sites and `from module import NAME` imports are unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_UNSET = object()


class Lazy:
    __slots__ = ("_factory", "_value")

    def __init__(self, factory: Callable[[], Any]) -> None:
        object.__setattr__(self, "_factory", factory)
        object.__setattr__(self, "_value", _UNSET)

    def _get(self) -> Any:
        if self._value is _UNSET:
            object.__setattr__(self, "_value", self._factory())
        return self._value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)

    def __or__(self, other: Any) -> Any:
        return self._get() | other

    def __ror__(self, other: Any) -> Any:
        return other | self._get()


def lazy_prompt(template: str) -> Lazy:
    def build():
        from langchain_core.prompts import ChatPromptTemplate

        return ChatPromptTemplate.from_template(template)

    return Lazy(build)


def lazy_parser(model: type) -> Lazy:
    def build():
        from langchain_core.output_parsers import PydanticOutputParser

        return PydanticOutputParser(pydantic_object=model)

    return Lazy(build)
