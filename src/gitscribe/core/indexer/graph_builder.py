"""
core/indexer/graph_builder.py
Resolve raw names (calls, imports, base classes) captured by parser.py into
symbol-id edges. Resolution is heuristic, not a full Python scope resolver, but
it is scoped: every resolved edge carries a confidence level.

Call resolution order (first match wins):
  1. `self.m()` / `cls.m()`  -> method `m` on the enclosing class or its resolvable bases   [exact]
     `super().m()`           -> method `m` on the bases only                                 [exact]
  2. `f()`                   -> module-level function/class `f` in the same file             [exact]
  3. `f()` / `x.f()` / `m.f()` where the name or receiver comes from an import
                              -> the symbol in the imported repo module (one re-export hop) [import]
                                 An import of an external module never falls through to a guess.
  4. `Cls.m()`               -> method on a class named `Cls` in the same file               [exact]
  5. last resort: a name that is unique repo-wide (functions/classes for bare calls,
     methods for `obj.m()`), excluding builtins and very common container/string methods     [heuristic]
Anything ambiguous or unknown stays unresolved: the edge is still recorded
(target_name set, resolved=False) so blast radius stays complete.

`SymbolResolver.resolve(name, source_file)` is the legacy name-only entry point and is unchanged.
"""

from __future__ import annotations

import builtins
import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from gitscribe.core.indexer.parser import LOCAL_RECEIVER, Symbol

CONFIDENCE_RANK = {"exact": 0, "import": 1, "heuristic": 2}

# Method names so common on builtins/stdlib objects that a unique repo-wide method with the same
# name is far more likely a coincidence than a call target.
COMMON_METHODS = frozenset(
    ["add", "append", "clear", "close", "copy", "count", "decode", "discard", "encode", "endswith", "extend", "find", "format", "get", "index", "insert", "items", "join", "keys", "lower", "lstrip", "open", "pop", "popitem", "read", "readline", "readlines", "remove", "replace", "reverse", "rstrip", "seek", "setdefault", "sort", "split", "startswith", "strip", "title", "update", "upper", "values", "write", "writelines"]
)

_MAX_REEXPORT_HOPS = 3


_TOKEN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _words(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text) if len(t) >= 2}


def _related(receiver: str, class_name: str) -> bool:
    """True when a variable name and a class name share a word (or a 3+ letter stem of one)."""
    for r in _words(receiver):
        for c in _words(class_name):
            if r == c or (len(r) >= 3 and len(c) >= 3 and (r.startswith(c) or c.startswith(r))):
                return True
    return False


class Edge:
    def __init__(
        self,
        source_id: int,
        target_name: str,
        edge_type: str,
        target_id: int | None = None,
        resolved: bool = False,
        receiver: str = "",
        confidence: str | None = None,
    ):
        self.source_id = source_id
        self.target_id = target_id
        self.target_name = target_name
        self.edge_type = edge_type
        self.resolved = resolved
        self.receiver = receiver
        self.confidence = confidence


# (bind_to, level, is_from) per local name, per file
Bindings = dict[str, dict[str, tuple[str, int, bool]]]


def _unique(ids: list[int] | None) -> int | None:
    return ids[0] if ids and len(ids) == 1 else None


class SymbolResolver:
    """Builds the lookup indexes once, then resolves many names in O(1) each.

    `symbols_with_ids`: [(id, obj)] where obj has name/file/kind and optionally parent/bases.
    `bindings`: per-file import bindings (see Bindings). `modules`: a modules.ModuleIndex.
    Both are optional: without them only same-file and repo-unique resolution is available.
    """

    def __init__(
        self,
        symbols_with_ids: Iterable[tuple[int, Any]],
        bindings: Bindings | None = None,
        modules: Any | None = None,
    ):
        self._bindings = bindings or {}
        self._modules = modules
        self._by_file: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        self._by_name: dict[str, list[int]] = defaultdict(list)
        self._top: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        self._fn_cls_by_name: dict[str, list[int]] = defaultdict(list)
        self._methods: dict[tuple[str, str], dict[str, list[int]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._methods_by_name: dict[str, list[int]] = defaultdict(list)
        self._classes_in_file: dict[tuple[str, str], list[int]] = defaultdict(list)
        self._classes_by_name: dict[str, list[int]] = defaultdict(list)
        self._class_info: dict[int, tuple[str, str, list[str]]] = {}
        self._method_owner: dict[int, str] = {}
        for sid, sym in symbols_with_ids:
            if sym.kind not in ("function", "class", "method"):
                continue
            parent = getattr(sym, "parent", None)
            self._by_file[sym.file][sym.name].append(sid)
            self._by_name[sym.name].append(sid)
            if sym.kind == "method":
                if parent:
                    self._methods[(sym.file, parent)][sym.name].append(sid)
                    self._method_owner[sid] = parent
                self._methods_by_name[sym.name].append(sid)
                continue
            self._fn_cls_by_name[sym.name].append(sid)
            if parent is None:
                self._top[sym.file][sym.name].append(sid)
            if sym.kind == "class":
                self._classes_in_file[(sym.file, sym.name)].append(sid)
                self._classes_by_name[sym.name].append(sid)
                self._class_info[sid] = (sym.file, sym.name, list(getattr(sym, "bases", None) or []))

    # -- legacy ---------------------------------------------------------------------------------
    def resolve(self, name: str, source_file: str) -> int | None:
        local = self._by_file.get(source_file, {}).get(name)
        if local and len(local) == 1:
            return local[0]
        repo_wide = self._by_name.get(name)
        if repo_wide and len(repo_wide) == 1:
            return repo_wide[0]
        return None

    # -- scoped ---------------------------------------------------------------------------------
    def resolve_call(
        self, receiver: str, name: str, source_file: str, source_parent: str | None = None
    ) -> tuple[int | None, str | None]:
        """(target_id, confidence) for one call site; (None, None) when unresolved."""
        if receiver == LOCAL_RECEIVER:
            return None, None  # a parameter / local variable / nested def, not a module symbol
        if receiver in ("self", "cls"):
            cid = self._own_class(source_parent, source_file)
            if cid is not None:
                hit = self._method_in_chain(cid, name, set())
                if hit is not None:
                    return hit, "exact"
            # not on the class or its resolvable bases: inherited from outside the repo or dynamic.
            # Guessing a same-named method of an unrelated class would be wrong more often than right.
            return None, None
        if receiver == "super":
            cid = self._own_class(source_parent, source_file)
            if cid is not None:
                for base in self._class_info[cid][2]:
                    base_id, _ = self.resolve_class(base, source_file)
                    if base_id is not None:
                        hit = self._method_in_chain(base_id, name, {cid})
                        if hit is not None:
                            return hit, "exact"
            return None, None
        if receiver == "":
            return self._resolve_bare(name, source_file)
        return self._resolve_attr(receiver, name, source_file)

    def resolve_class(self, name: str, source_file: str) -> tuple[int | None, str | None]:
        local = _unique(self._classes_in_file.get((source_file, name)))
        if local is not None:
            return local, "exact"
        bound = self._bindings.get(source_file, {}).get(name)
        if bound is not None:
            target = self._resolve_binding(source_file, bound)
            if target is not None and target in self._class_info:
                return target, "import"
            return None, None  # imported (external or not a class): never guess
        unique = _unique(self._classes_by_name.get(name))
        return (unique, "heuristic") if unique is not None else (None, None)

    # -- helpers --------------------------------------------------------------------------------
    def _own_class(self, parent: str | None, file: str) -> int | None:
        return _unique(self._classes_in_file.get((file, parent))) if parent else None

    def _method_in_chain(self, class_id: int, name: str, seen: set[int]) -> int | None:
        if class_id in seen:
            return None
        seen.add(class_id)
        file, cname, bases = self._class_info[class_id]
        hit = _unique(self._methods.get((file, cname), {}).get(name))
        if hit is not None:
            return hit
        for base in bases:
            base_id, _ = self.resolve_class(base, file)
            if base_id is not None:
                hit = self._method_in_chain(base_id, name, seen)
                if hit is not None:
                    return hit
        return None

    def _module_symbol(self, mod_file: str | None, name: str, hops: int = 0) -> int | None:
        """Top-level symbol `name` in `mod_file`, following one-level re-exports."""
        if mod_file is None:
            return None
        hit = _unique(self._top.get(mod_file, {}).get(name))
        if hit is not None or hops >= _MAX_REEXPORT_HOPS:
            return hit
        bound = self._bindings.get(mod_file, {}).get(name)
        if bound is not None:
            return self._resolve_binding(mod_file, bound, hops + 1)
        return None

    def _resolve_binding(
        self, file: str, bound: tuple[str, int, bool], hops: int = 0
    ) -> int | None:
        """Symbol a `from m import x` binding points at (None: external, module or missing)."""
        bind_to, level, is_from = bound
        if not is_from or self._modules is None:
            return None
        module, _, alias = bind_to.rpartition(".")
        if not module and not level:
            return None
        mod_file = self._modules.resolve(module, file, level)
        return self._module_symbol(mod_file, alias, hops)

    def _binding_module(
        self, file: str, bound: tuple[str, int, bool], rest: str
    ) -> tuple[bool, str | None]:
        """(refers_to_a_module, repo file). `rest` is the remaining dotted receiver after the
        bound name. External modules give (True, None); a class/function binding (False, None)."""
        if self._modules is None:
            return False, None
        bind_to, level, is_from = bound
        suffix = f".{rest}" if rest else ""
        if not is_from:
            return True, self._modules.resolve(bind_to + suffix, file, 0)
        module, _, alias = bind_to.rpartition(".")
        base = f"{module}.{alias}" if module else alias
        sub = self._modules.resolve(base + suffix, file, level)
        return (True, sub) if sub is not None else (False, None)

    def _resolve_bare(self, name: str, file: str) -> tuple[int | None, str | None]:
        local = _unique(self._top.get(file, {}).get(name))
        if local is not None:
            return local, "exact"
        bound = self._bindings.get(file, {}).get(name)
        if bound is not None:
            target = self._resolve_binding(file, bound)
            return (target, "import") if target is not None else (None, None)
        if hasattr(builtins, name):
            return None, None
        unique = _unique(self._fn_cls_by_name.get(name))
        return (unique, "heuristic") if unique is not None else (None, None)

    def _resolve_attr(
        self, receiver: str, name: str, file: str
    ) -> tuple[int | None, str | None]:
        root, _, rest = receiver.partition(".")
        bound = self._bindings.get(file, {}).get(root) if root != "?" else None
        if not rest and root != "?":
            cid = _unique(self._classes_in_file.get((file, root)))
            if cid is not None:  # Cls.method()
                hit = self._method_in_chain(cid, name, set())
                if hit is not None:
                    return hit, "exact"
        if bound is not None:
            is_module, mod_file = self._binding_module(file, bound, rest)
            if is_module:
                hit = self._module_symbol(mod_file, name)
                return (hit, "import") if hit is not None else (None, None)
            if not rest:  # from m import Cls ; Cls.method()
                cls_id = self._resolve_binding(file, bound)
                if cls_id is not None and cls_id in self._class_info:
                    hit = self._method_in_chain(cls_id, name, set())
                    if hit is not None:
                        return hit, "import"
            return None, None  # imported (external or unknown): never guess
        return self._heuristic_method(name, receiver)

    def _heuristic_method(self, name: str, receiver: str) -> tuple[int | None, str | None]:
        """`obj.m()` with nothing known about `obj`: accept the repo's only method named `m` only
        when the receiver's name is related to that method's class (`registry` ~ ScannerRegistry).
        Without that, a method name that is unique here (`invoke`, `start`) is just as likely a call on
        a library object, and a wrong edge is worse than an unresolved one."""
        if name in COMMON_METHODS or (name.startswith("__") and name.endswith("__")):
            return None, None
        unique = _unique(self._methods_by_name.get(name))
        if unique is None or receiver == "?":
            return None, None
        owner = self._method_owner.get(unique, "")
        if not _related(receiver.rsplit(".", 1)[-1], owner):
            return None, None
        return unique, "heuristic"


def build_edges(
    symbols_with_ids: list[tuple[int, Symbol]], resolver: SymbolResolver | None = None
) -> list[Edge]:
    """symbols_with_ids: [(symbol_id, Symbol), ...] as persisted. Pass a `resolver` built over the
    whole index (with bindings) for scoped resolution; without one, a name-only resolver over
    just these symbols is used."""
    resolver = resolver or SymbolResolver(symbols_with_ids)
    edges: list[Edge] = []

    for sid, sym in symbols_with_ids:
        if sym.kind == "import":
            # Import edges stay unresolved by design; file-level imports live in `file_deps`.
            edges.append(Edge(source_id=sid, target_name=sym.name, edge_type="imports"))
            continue

        refs = sym.call_refs or [("", c) for c in sym.calls]
        for receiver, called_name in refs:
            target_id, confidence = resolver.resolve_call(receiver, called_name, sym.file, sym.parent)
            edges.append(
                Edge(
                    source_id=sid,
                    target_name=called_name,
                    edge_type="calls",
                    target_id=target_id,
                    resolved=target_id is not None,
                    receiver=receiver,
                    confidence=confidence,
                )
            )

        for base_name in sym.bases:
            target_id, confidence = resolver.resolve_class(base_name, sym.file)
            edges.append(
                Edge(
                    source_id=sid,
                    target_name=base_name,
                    edge_type="inherits",
                    target_id=target_id,
                    resolved=target_id is not None,
                    confidence=confidence,
                )
            )

    return edges
