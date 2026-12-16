from gitscribe.core.indexer.index_store import CallNode, CallTree
from gitscribe import graph_view


def node(name, depth, **kw):
    return CallNode(symbol_id=depth, name=name, kind="function", file="a.py", lineno=1, depth=depth, **kw)


def test_tree_marks_guesses_cycles_and_legend():
    root = node("root", 0)
    guess = node("guess", 1, confidence="heuristic")
    cyc = node("root", 2, cycle=True, confidence="exact")
    guess.children.append(cyc)
    root.children.append(guess)
    text = "\n".join(t for t, _ in graph_view.render_tree(CallTree(root=root, direction="callee", nodes=3)))
    assert "~ guess" in text and "↻" in text and "heuristic" in text


def test_empty_tree_and_external():
    tree = CallTree(root=node("r", 0), direction="caller", nodes=1, external=["x.y"])
    text = "\n".join(t for t, _ in graph_view.render_tree(tree))
    assert "(none)" in text and "x.y" in text
