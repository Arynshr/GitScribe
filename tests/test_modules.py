from gitscribe.core.indexer.modules import ModuleIndex, find_cycles, import_targets

FILES = ["src/app/__init__.py", "src/app/core.py", "src/app/util/io.py", "tools/helper.py", "tools/run.py"]


def test_absolute_and_src_layout_resolution():
    m = ModuleIndex(FILES, ".")
    assert m.resolve("app.core", "tools/run.py") == "src/app/core.py"
    assert m.resolve("app", "tools/run.py") == "src/app/__init__.py"
    assert m.resolve("app.util.io", "src/app/core.py") == "src/app/util/io.py"


def test_external_and_single_component_do_not_match_by_suffix():
    m = ModuleIndex(FILES, ".")
    assert m.resolve("io", "src/app/core.py") is None  # stdlib io must not hit app/util/io.py
    assert m.resolve("os.path", "src/app/core.py") is None


def test_relative_imports():
    m = ModuleIndex(FILES, ".")
    assert m.resolve("core", "src/app/__init__.py", level=1) == "src/app/core.py"
    assert m.resolve("io", "src/app/core.py", level=1) is None
    assert m.resolve("util.io", "src/app/core.py", level=1) == "src/app/util/io.py"


def test_script_style_sibling_import():
    m = ModuleIndex(FILES, ".")
    assert m.resolve("helper", "tools/run.py") == "tools/helper.py"


def test_import_targets_from_and_plain():
    m = ModuleIndex(FILES, ".")
    assert import_targets(m, "tools/run.py", "app.core.thing", "thing", "app.core.thing", 0, "from") == {"src/app/core.py"}
    assert import_targets(m, "tools/run.py", "app.util.io", "app", "app", 0, "import") == {"src/app/util/io.py"}


def test_find_cycles():
    graph = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}
    assert find_cycles(graph) == [["a", "b", "c"]]
    assert find_cycles({"a": {"b"}}) == []
