"""core/indexer/modules.py — map dotted import names to indexed repo files.

Pure functions over a list of file paths (stdlib only). Used by graph_builder
(to resolve imported names to symbols) and by the file dependency graph.

Resolution is conservative: an import resolves only when the match is
unambiguous. An import that does not resolve is treated as external (stdlib or
third-party), never guessed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

# A repo-relative path may carry up to this many leading directories that are not part of the
# import name (e.g. `src/` in a src layout). Longer prefixes are not matched by suffix.
_MAX_DROPPED_PREFIX = 2
# Directories that conventionally hold the importable packages rather than being part of their name.
# Only behind one of these may a single-component name (`import app` for src/app) match by suffix.
_SOURCE_ROOTS = frozenset({"src", "lib", "source", "python"})


def relative_posix(file: str, repo_root: str) -> str:
    rel = os.path.relpath(os.path.abspath(file), os.path.abspath(repo_root))
    return rel.replace(os.sep, "/")


def _parts(rel: str) -> tuple[str, ...]:
    parts = rel[:-3].split("/") if rel.endswith(".py") else rel.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return tuple(parts)


class ModuleIndex:
    def __init__(self, files: Iterable[str], repo_root: str = "."):
        self._rel: dict[str, str] = {}  # file -> repo-relative posix path
        self._by_full: dict[tuple[str, ...], str] = {}
        self._by_suffix: dict[tuple[str, ...], set[str]] = {}
        self._package_dirs: set[tuple[str, ...]] = set()
        for file in files:
            if not file.endswith(".py"):
                continue
            rel = relative_posix(file, repo_root)
            self._rel[file] = rel
            parts = _parts(rel)
            if not parts:
                continue
            self._by_full.setdefault(parts, file)
            if rel.endswith("/__init__.py") or rel == "__init__.py":
                self._package_dirs.add(parts)
            for drop in range(1, _MAX_DROPPED_PREFIX + 1):
                suffix = parts[drop:]
                # a bare single-component suffix (`io`, `types`) would match stdlib names too easily
                if len(suffix) >= 2 or (suffix and all(p in _SOURCE_ROOTS for p in parts[:drop])):
                    self._by_suffix.setdefault(suffix, set()).add(file)

    def module_name(self, file: str) -> str | None:
        rel = self._rel.get(file)
        return ".".join(_parts(rel)) if rel else None

    def _dir_parts(self, importer: str) -> tuple[str, ...]:
        rel = self._rel.get(importer)
        if rel is None:
            return ()
        return tuple(rel.split("/")[:-1])

    def resolve(self, dotted: str, importer: str, level: int = 0) -> str | None:
        """File that `dotted` refers to when imported from `importer`, or None (external,
        ambiguous or not a repo module)."""
        if level:
            base = self._dir_parts(importer)
            up = level - 1
            if up > len(base):
                return None
            base = base[: len(base) - up]
            parts = base + (tuple(dotted.split(".")) if dotted else ())
            return self._by_full.get(parts) if parts else None
        if not dotted:
            return None
        parts = tuple(dotted.split("."))
        hit = self._by_full.get(parts)
        if hit is not None:
            return hit
        cands = self._by_suffix.get(parts)
        if cands and len(cands) == 1:
            return next(iter(cands))
        # script-style sibling import (`import helper` next to the importing file), only when the
        # importer's directory is not a package
        here = self._dir_parts(importer)
        if here not in self._package_dirs:
            return self._by_full.get(here + parts)
        return None


def import_targets(
    index: ModuleIndex, importer: str, name: str, bound_as: str | None, bind_to: str | None,
    level: int, kind: str | None,
) -> set[str]:
    """Repo files an import row depends on (excluding the importer itself)."""
    found: set[str] = set()
    if kind == "from":
        module, _, alias = name.rpartition(".")
        if not module and not alias:
            return found
        if module or level:
            mod_file = index.resolve(module, importer, level)
            if mod_file:
                found.add(mod_file)
        sub = index.resolve(f"{module}.{alias}" if module else alias, importer, level)
        if sub:
            found.add(sub)
    elif kind == "import":
        # `import a.b` keeps name "a.b"; `import a.b as c` keeps name "c" and bind_to "a.b"
        dotted = name if name != bound_as else (bind_to or name)
        mod_file = index.resolve(dotted, importer, 0)
        if mod_file:
            found.add(mod_file)
    found.discard(importer)
    return found


def find_cycles(edges: dict[str, set[str]], max_cycles: int = 50) -> list[list[str]]:
    """Strongly connected components with more than one node (import cycles), via an
    iterative Tarjan. Each cycle is returned sorted; the list is sorted for determinism."""
    index_of: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0
    nodes = sorted(set(edges) | {d for ds in edges.values() for d in ds})
    for root in nodes:
        if root in index_of:
            continue
        work: list[tuple[str, list[str]]] = [(root, sorted(edges.get(root, ())))]
        index_of[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, todo = work[-1]
            if todo:
                nxt = todo.pop(0)
                if nxt not in index_of:
                    index_of[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, sorted(edges.get(nxt, ()))))
                elif nxt in on_stack:
                    low[node] = min(low[node], index_of[nxt])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                comp = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == node:
                        break
                if len(comp) > 1:
                    result.append(sorted(comp))
    result.sort()
    return result[:max_cycles]
