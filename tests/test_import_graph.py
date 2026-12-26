"""Check internal runtime dependencies directly from source, including imports inside functions."""

import ast
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "local_crawler"
# Only these modules may participate in the remaining query cycle.
QUERY_CYCLE = {
    "_korean_passages", "_korean_table_grounding", "_korean_table_layout", "_korean_table_lead",
    "_korean_table_lookup", "_korean_work_credit", "_korean_year_table", "_preserved_table",
    "_prose_evidence", "_research_handoff", "_section_notes", "_section_scope", "_table_focus",
    "query_intent", "scrape_fields",
}


class _Imports(ast.NodeVisitor):
    def __init__(self, package, name):
        self.name = name
        self.package = package
        self.names = set()
        self.type_guards = {"TYPE_CHECKING"}

    def visit_If(self, node):
        guard = node.test
        if (isinstance(guard, ast.Name) and guard.id in self.type_guards
                or isinstance(guard, ast.Attribute) and guard.attr == "TYPE_CHECKING"):
            for statement in node.orelse:
                self.visit(statement)
        else:
            self.generic_visit(node)

    def visit_Import(self, node):
        self.names.update(alias.name for alias in node.names)

    def visit_ImportFrom(self, node):
        module = resolve_name("." * node.level + (node.module or ""), self.package)
        if module == "typing":
            self.type_guards.update(a.asname for a in node.names if a.name == "TYPE_CHECKING" and a.asname)
        if module != self.package or self.name != self.package:
            self.names.add(module)
        # A name in "from package import name" may itself be a module.
        self.names.update(f"{module}.{alias.name}" for alias in node.names)


def _graph(root):
    imports = {}
    for path in root.rglob("*.py"):
        package = ".".join(path.parent.relative_to(root.parent).parts)
        name = package if path.stem == "__init__" else f"{package}.{path.stem}"
        visitor = _Imports(package, name)
        visitor.visit(ast.parse(path.read_bytes(), filename=str(path)))
        imports[name] = visitor.names
    return {name: targets & imports.keys() for name, targets in imports.items()}


def _reachable(graph, name):
    seen = set()
    pending = graph[name].copy()
    while pending:
        target = pending.pop()
        seen.add(target)
        pending.update(graph[target] - seen)
    return seen


def _cycles(graph):
    reach = {name: _reachable(graph, name) for name in graph}
    cycles = set()
    for name, targets in reach.items():
        if name in targets:
            members = {t.removeprefix("local_crawler.") for t in targets if name in reach[t]}
            cycles.add(frozenset(members))
    return cycles


def test_no_import_cycles():
    cycles = [", ".join(sorted(group)) for group in _cycles(_graph(ROOT)) if not group <= QUERY_CYCLE]
    assert not cycles, "Import cycles:\n" + "\n".join(sorted(cycles))


def test_nested_imports_count_but_type_checks_do_not(tmp_path):
    root = tmp_path / "local_crawler"
    sub = root / "desktop"
    sub.mkdir(parents=True)
    (root / "a.py").write_text("from .desktop.b import read", encoding="utf-8")
    (sub / "b.py").write_text("""
from typing import TYPE_CHECKING as checking
if checking:
    from .. import c
def read():
    from .. import a
""", encoding="utf-8")
    (root / "c.py").write_text("import local_crawler.a", encoding="utf-8")
    assert _cycles(_graph(root)) == {frozenset({"a", "desktop.b"})}
