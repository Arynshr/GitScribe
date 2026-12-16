from types import SimpleNamespace

from gitscribe.core.indexer.graph_builder import SymbolResolver, build_edges
from gitscribe.core.indexer.modules import ModuleIndex
from gitscribe.core.indexer.parser import SymbolVisitor
import ast


def sym(name, kind, file, parent=None, bases=()):
    return SimpleNamespace(name=name, kind=kind, file=file, parent=parent, bases=list(bases))


def parse(src, file="m.py"):
    v = SymbolVisitor(file)
    v.visit(ast.parse(src))
    return v.symbols


def test_parser_records_receivers_and_dedupes():
    s = parse("class A:\n    def f(self):\n        self.g()\n        self.g()\n        os.path.join()\n        h()\n        super().f()\n")
    f = next(x for x in s if x.name == "f")
    assert f.call_refs.count(("self", "g")) == 1  # distinct call sites only
    for ref in [("os.path", "join"), ("", "h"), ("super", "f")]:
        assert ref in f.call_refs
    assert f.calls.count("g") == 1


def test_parser_records_import_bindings():
    s = {x.bound_as: x for x in parse("import a.b\nimport c.d as e\nfrom m import x as y\nfrom . import z\n")}
    assert s["a"].bind_to == "a" and s["a"].imp_kind == "import"
    assert s["e"].bind_to == "c.d"
    assert s["y"].bind_to == "m.x" and s["y"].imp_kind == "from"
    assert s["z"].import_level == 1


def test_self_call_resolves_to_own_class_not_other_class():
    syms = [
        (10, sym("A", "class", "a.py")),
        (11, sym("B", "class", "a.py")),
        (1, sym("run", "method", "a.py", "A")),
        (2, sym("run", "method", "a.py", "B")),
        (3, sym("go", "method", "a.py", "B")),
    ]
    r = SymbolResolver(syms)
    assert r.resolve_call("self", "run", "a.py", "B") == (2, "exact")


def test_self_call_follows_base_class():
    syms = [
        (1, sym("A", "class", "a.py")),
        (2, sym("run", "method", "a.py", "A")),
        (3, sym("B", "class", "a.py", bases=["A"])),
        (4, sym("go", "method", "a.py", "B")),
    ]
    assert SymbolResolver(syms).resolve_call("self", "run", "a.py", "B") == (2, "exact")


def test_super_skips_own_class():
    syms = [
        (1, sym("A", "class", "a.py")),
        (2, sym("f", "method", "a.py", "A")),
        (3, sym("B", "class", "a.py", bases=["A"])),
        (4, sym("f", "method", "a.py", "B")),
    ]
    assert SymbolResolver(syms).resolve_call("super", "f", "a.py", "B") == (2, "exact")


def test_bare_call_does_not_match_a_method():
    syms = [(1, sym("run", "method", "a.py", "A")), (2, sym("caller", "function", "b.py"))]
    assert SymbolResolver(syms).resolve_call("", "run", "b.py") == (None, None)


def test_self_call_not_found_in_the_class_chain_is_not_guessed_elsewhere():
    syms = [
        (1, sym("A", "class", "a.py")), (2, sym("go", "method", "a.py", "A")),
        (3, sym("invoke", "method", "other.py", "Unrelated")),
    ]
    assert SymbolResolver(syms).resolve_call("self", "invoke", "a.py", "A") == (None, None)


def test_call_to_a_local_name_is_never_resolved_to_a_module_symbol():
    from gitscribe.core.indexer.parser import LOCAL_RECEIVER

    parsed = {x.name: x for x in parse("def f(progress, cb=None):\n    progress(1)\n    done()\n    def inner():\n        pass\n    inner()\n")}
    refs = parsed["f"].call_refs
    assert (LOCAL_RECEIVER, "progress") in refs and (LOCAL_RECEIVER, "inner") in refs and ("", "done") in refs
    lazy = {x.name: x for x in parse("def g():\n    from m import helper\n    helper()\n")}
    assert ("", "helper") in lazy["g"].call_refs  # a function-level import is not a local variable
    syms = [(1, sym("progress", "function", "other.py"))]
    assert SymbolResolver(syms).resolve_call(LOCAL_RECEIVER, "progress", "a.py") == (None, None)


def test_builtin_name_not_guessed():
    syms = [(1, sym("print", "function", "other.py"))]
    assert SymbolResolver(syms).resolve_call("", "print", "a.py") == (None, None)


def test_common_method_name_not_guessed_for_unknown_receiver():
    syms = [(1, sym("get", "method", "a.py", "Cache"))]
    assert SymbolResolver(syms).resolve_call("x", "get", "b.py") == (None, None)


def test_unique_method_guess_needs_a_receiver_related_to_the_class():
    syms = [(1, sym("frobnicate", "method", "a.py", "Frobnicator"))]
    r = SymbolResolver(syms)
    assert r.resolve_call("frobber", "frobnicate", "b.py") == (None, None)  # "frobber" vs "frobnicator": no shared stem
    assert r.resolve_call("frob", "frobnicate", "b.py") == (1, "heuristic")
    assert r.resolve_call("self.frobnicator", "frobnicate", "b.py") == (1, "heuristic")
    assert r.resolve_call("x", "frobnicate", "b.py") == (None, None)  # unrelated name: could be any library object
    assert r.resolve_call("?", "frobnicate", "b.py") == (None, None)  # not a name at all


def test_import_binding_resolves_across_files_and_blocks_guessing_for_external():
    syms = [(1, sym("helper", "function", "pkg/base.py")), (2, sym("join", "function", "pkg/util.py"))]
    modules = ModuleIndex(["pkg/base.py", "pkg/util.py", "main.py"], ".")
    bindings = {"main.py": {"helper": ("pkg.base.helper", 0, True), "join": ("os.path.join", 0, True)}}
    r = SymbolResolver(syms, bindings=bindings, modules=modules)
    assert r.resolve_call("", "helper", "main.py") == (1, "import")
    # imported from an external module: must NOT fall back to the unrelated repo `join`
    assert r.resolve_call("", "join", "main.py") == (None, None)


def test_module_alias_attribute_call():
    syms = [(1, sym("helper", "function", "pkg/base.py"))]
    modules = ModuleIndex(["pkg/base.py", "main.py"], ".")
    bindings = {"main.py": {"pb": ("pkg.base", 0, False), "np": ("numpy", 0, False)}}
    r = SymbolResolver(syms, bindings=bindings, modules=modules)
    assert r.resolve_call("pb", "helper", "main.py") == (1, "import")
    assert r.resolve_call("np", "helper", "main.py") == (None, None)


def test_build_edges_without_resolver_keeps_legacy_behaviour():
    from gitscribe.core.indexer.parser import Symbol

    syms = [
        (1, Symbol(name="helper", kind="function", file="a.py", lineno=1)),
        (2, Symbol(name="caller", kind="function", file="a.py", lineno=3, calls=["helper"])),
    ]
    edges = [e for e in build_edges(syms) if e.edge_type == "calls"]
    assert edges[0].target_id == 1 and edges[0].confidence == "exact"
