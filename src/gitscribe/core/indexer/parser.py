"""
core/indexer/parser.py
Stage 2, Step 1: AST-based symbol extraction. Python-only, stdlib `ast`.

Each function/class/method symbol also captures a `docstring` (via
`ast.get_docstring()`) and a `snippet` (first few body statements, for
undocumented symbols) — this is what embedder.py embeds, so semantic
search has real natural-language/code content to match against instead
of just identifiers. Both fields are transient (in-memory only, not
persisted to the DB — see index_store.py).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from gitscribe.core.diff_parser import filter_ignored_files, load_ignore_spec
from gitscribe.core.telemetry import logger

SymbolKind = Literal["function", "class", "method", "import"]

# Caps keep embedding input bounded, same spirit as embedder.py's calls[:10].
_DOCSTRING_CHAR_CAP = 400
_SNIPPET_STATEMENT_CAP = 3
_SNIPPET_STATEMENT_CHAR_CAP = 100


# receiver recorded for a bare call to a name bound inside the calling function (never resolvable)
LOCAL_RECEIVER = "<local>"


class Symbol(BaseModel):
    name: str
    kind: SymbolKind
    file: str
    lineno: int
    end_lineno: int | None = None
    parent: str | None = None  # class name, if kind == "method"
    calls: list[str] = Field(
        default_factory=list
    )  # raw call names, resolved later in graph_builder
    bases: list[str] = Field(default_factory=list)  # raw base-class names, kind == "class" only
    docstring: str | None = (
        None  # cleaned via ast.get_docstring(); None if absent or kind == "import"
    )
    snippet: str | None = None  # first few body statements (unparsed), docstring itself excluded
    # (receiver, name) per distinct call site. receiver is "" for a bare call `f()`, "self"/"cls"/
    # "super" for those, a dotted name for `a.b.f()`, or "?" when it is not a plain name chain.
    call_refs: list[tuple[str, str]] = Field(default_factory=list)
    # Import symbols only. `bound_as` is the local name the import creates, `bind_to` the dotted
    # target that local name refers to, `import_level` the number of leading dots of a relative
    # import and `imp_kind` is "import" or "from".
    bound_as: str | None = None
    bind_to: str | None = None
    import_level: int = 0
    imp_kind: str | None = None


class SymbolVisitor(ast.NodeVisitor):
    """Walks a single module's AST and collects symbols.

    Scope rule: methods are recorded with `parent` set to the enclosing
    class name so graph_builder can later scope call resolution correctly.
    Nested functions (defined inside another function) are recorded but
    not treated as top-level embeddable symbols — kept for completeness
    only, per the "track but don't embed" decision.
    """

    def __init__(self, file_path: str):
        self.file_path = file_path
        self.symbols: list[Symbol] = []
        self._class_stack: list[str] = []
        self._func_stack: list[str] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        docstring, snippet = self._extract_docstring_and_snippet(node)
        self.symbols.append(
            Symbol(
                name=node.name,
                kind="class",
                file=self.file_path,
                lineno=node.lineno,
                end_lineno=getattr(node, "end_lineno", None),
                parent=self._class_stack[-1] if self._class_stack else None,
                bases=self._extract_bases(node),
                docstring=docstring,
                snippet=snippet,
            )
        )
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        is_nested = bool(self._func_stack)
        in_class = bool(self._class_stack) and not is_nested
        kind = "method" if in_class else "function"

        docstring, snippet = self._extract_docstring_and_snippet(node)
        sym = Symbol(
            name=node.name,
            kind=kind,
            file=self.file_path,
            lineno=node.lineno,
            end_lineno=getattr(node, "end_lineno", None),
            parent=self._class_stack[-1] if in_class else None,
            docstring=docstring,
            snippet=snippet,
        )
        sym.calls = self._extract_calls(node)
        sym.call_refs = self._extract_call_refs(node)

        # Nested functions are tracked but flagged, not treated as
        # first-class symbols for embedding (per Stage 2 scope decision).
        if not is_nested:
            self.symbols.append(sym)

        self._func_stack.append(node.name)
        self.generic_visit(node)
        self._func_stack.pop()

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.symbols.append(
                Symbol(
                    name=alias.asname or alias.name,
                    kind="import",
                    file=self.file_path,
                    lineno=node.lineno,
                    end_lineno=getattr(node, "end_lineno", None),
                    # `import a.b` binds only `a`; `import a.b as c` binds `c` to a.b
                    bound_as=alias.asname or alias.name.split(".")[0],
                    bind_to=alias.name if alias.asname else alias.name.split(".")[0],
                    imp_kind="import",
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            star = alias.name == "*"
            self.symbols.append(
                Symbol(
                    name=f"{module}.{alias.name}" if module else alias.name,
                    kind="import",
                    file=self.file_path,
                    lineno=node.lineno,
                    end_lineno=getattr(node, "end_lineno", None),
                    bound_as=None if star else (alias.asname or alias.name),
                    bind_to=None if star else (f"{module}.{alias.name}" if module else alias.name),
                    import_level=node.level or 0,
                    imp_kind="from",
                )
            )

    @staticmethod
    def _extract_bases(node: ast.ClassDef) -> list[str]:
        bases = []
        for b in node.bases:
            if isinstance(b, ast.Name):
                bases.append(b.id)
            elif isinstance(b, ast.Attribute):
                bases.append(b.attr)
        return bases

    @staticmethod
    def _extract_calls(node: ast.AST) -> list[str]:
        """Distinct raw call names within a function body, in first-seen order.
        Resolution to symbol IDs happens in graph_builder, not here."""
        seen: dict[str, None] = {}
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                func = child.func
                if isinstance(func, ast.Name):
                    seen.setdefault(func.id)
                elif isinstance(func, ast.Attribute):
                    seen.setdefault(func.attr)
        return list(seen)

    @staticmethod
    def _receiver_of(func: ast.Attribute) -> str:
        value = func.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "super"
        ):
            return "super"
        parts: list[str] = []
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if isinstance(value, ast.Name):
            parts.append(value.id)
            return ".".join(reversed(parts))
        return "?"

    @staticmethod
    def _local_names(node: ast.AST) -> set[str]:
        """Names bound inside a function: parameters, assignment/for/with/except/walrus targets, nested defs. A bare call to one of these is a call to that local, never to a
        module-level function of the same name."""
        names: set[str] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
                if arg is not None:
                    names.add(arg.arg)
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                names.add(child.id)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child is not node:
                names.add(child.name)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                names.add(child.name)
        # imports are deliberately NOT local: a function-level (lazy) import still binds a module or
        # a repo symbol, and it is resolved through the file's import bindings
        return names

    @classmethod
    def _extract_call_refs(cls, node: ast.AST) -> list[tuple[str, str]]:
        """Distinct (receiver, name) pairs: what lets graph_builder tell `self.run()`,
        `module.run()` and a bare `run()` apart instead of collapsing them to `run`.
        A bare call to a local name (parameter, local variable, nested def) is recorded with the
        receiver LOCAL_RECEIVER so it is never resolved to a module-level symbol."""
        local = cls._local_names(node)
        seen: dict[tuple[str, str], None] = {}
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            func = child.func
            if isinstance(func, ast.Name):
                seen.setdefault((LOCAL_RECEIVER if func.id in local else "", func.id))
            elif isinstance(func, ast.Attribute):
                seen.setdefault((cls._receiver_of(func), func.attr))
        return list(seen)

    @staticmethod
    def _extract_docstring_and_snippet(
        node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> tuple[str | None, str | None]:
        """Returns (docstring, snippet). `snippet` previews the first few
        real body statements, excluding the docstring itself. Falls back
        to None rather than raising, so one bad symbol can't abort a
        whole repo parse.
        """
        docstring = ast.get_docstring(node, clean=True)
        if docstring:
            docstring = docstring.strip().replace("\n", " ")[:_DOCSTRING_CHAR_CAP]

        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(getattr(body[0], "value", None), ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body = body[1:]  # skip the docstring statement itself

        snippet_parts: list[str] = []
        for stmt in body[:_SNIPPET_STATEMENT_CAP]:
            try:
                unparsed = ast.unparse(stmt).strip().replace("\n", " ")
            except Exception:
                continue
            if unparsed:
                snippet_parts.append(unparsed[:_SNIPPET_STATEMENT_CHAR_CAP])

        snippet = " | ".join(snippet_parts) if snippet_parts else None
        return docstring, snippet


def parse_file(path: str) -> list[Symbol]:
    source = Path(path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=path)
    visitor = SymbolVisitor(path)
    visitor.visit(tree)
    return visitor.symbols


def discover_python_files(repo_root: str = ".") -> list[str]:
    """Reuses diff_parser's ignore-spec logic instead of reimplementing
    ignore handling — single source of truth for what gets excluded.
    """
    spec = load_ignore_spec(repo_root=repo_root)
    all_py = [str(p) for p in Path(repo_root).rglob("*.py")]
    return filter_ignored_files(all_py, spec)


def parse_repo(repo_root: str = ".") -> list[Symbol]:
    symbols: list[Symbol] = []
    for file_path in discover_python_files(repo_root):
        try:
            symbols.extend(parse_file(file_path))
        except SyntaxError as e:
            # stderr via the logger, never stdout - parse_repo() feeds
            # `gitscribe index`, whose --json output must be clean JSON
            # on stdout with nothing else interleaved into it.
            logger.warning("skipping %s: %s", file_path, e)
    return symbols


if __name__ == "__main__":
    import sys

    root = sys.argv[1] if len(sys.argv) > 1 else "."
    for sym in parse_repo(root):
        scope = f"{sym.parent}." if sym.parent else ""
        print(f"{sym.kind:9} {sym.file}:{sym.lineno:<5} {scope}{sym.name}")
