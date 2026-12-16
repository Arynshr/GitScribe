"""Human-readable rendering of the call tree and file dependency views.

Pure functions returning (text, severity) lines so the CLI prints them through `console.line`
and tests can assert on them without a terminal.
"""

from __future__ import annotations

from gitscribe.core.indexer.index_store import CallNode, CallTree, FileDep

Line = tuple[str, str]  # (text, severity: "info" | "warning")

_LEGEND = "~ = guessed from a unique name (heuristic); ↻ = already on this path"


def _label(node: CallNode) -> str:
    name = f"{node.parent}.{node.name}" if node.parent else node.name
    return f"{name}  {node.file}:{node.lineno}"


def render_tree(tree: CallTree) -> list[Line]:
    heading = "Callees (what it calls)" if tree.direction == "callee" else "Callers (who calls it)"
    lines: list[Line] = [(f"{heading} — {_label(tree.root)}", "info")]
    guessed = False

    def walk(node: CallNode, prefix: str) -> None:
        nonlocal guessed
        kids = node.children
        for i, child in enumerate(kids):
            last = i == len(kids) - 1 and not node.truncated
            mark = "~ " if child.confidence == "heuristic" else ""
            guessed = guessed or bool(mark)
            tail = "  ↻" if child.cycle else ""
            lines.append((f"{prefix}{'└─ ' if last else '├─ '}{mark}{_label(child)}{tail}", "warning" if mark else "info"))
            if not child.cycle:
                walk(child, prefix + ("   " if last else "│  "))
        if node.truncated:
            lines.append((f"{prefix}└─ … {node.truncated} more (fan-out capped per node)", "info"))

    walk(tree.root, "")
    if not tree.root.children:
        lines.append(("  (none)", "info"))
    if tree.external:
        shown = ", ".join(tree.external[:12])
        more = f" … +{len(tree.external) - 12}" if len(tree.external) > 12 else ""
        lines.append((f"  not resolved inside the repo (external or dynamic): {shown}{more}", "info"))
    if tree.truncated:
        lines.append(("  tree cut at the node limit; narrow with --depth or --min-confidence", "warning"))
    if guessed:
        lines.append((f"  {_LEGEND}", "info"))
    return lines


def render_files(file: str, imports: list[FileDep], imported_by: list[FileDep]) -> list[Line]:
    lines: list[Line] = [(f"File dependencies — {file}", "info")]
    for title, items in (("Imports", imports), ("Imported by (file-level blast radius)", imported_by)):
        lines.append((f"\n{title}:", "info"))
        if not items:
            lines.append(("  (none in the repo)", "info"))
        for dep in items:
            lines.append((f"{'  ' * dep.depth}└─ {dep.file}  [depth {dep.depth}]", "info"))
    return lines


def render_cycles(cycles: list[list[str]]) -> list[Line]:
    if not cycles:
        return [("no import cycles found", "info")]
    lines: list[Line] = [(f"{len(cycles)} import cycle(s):", "warning")]
    for i, group in enumerate(cycles, 1):
        lines.append((f"  {i}. " + "  ⇄  ".join(group), "warning"))
    return lines
