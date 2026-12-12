"""Minimal offline linter (no third-party deps): unused imports, undefined names, bare-except-pass.

Not a replacement for ruff/pyflakes - run those in CI when available. This exists so the
project can be statically checked in a sandbox with no network access.
"""
from __future__ import annotations

import ast
import builtins
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__path__"}


class Scope(ast.NodeVisitor):
    def __init__(self, tree: ast.Module):
        self.defined: set[str] = set(BUILTINS)
        self.imported: dict[str, int] = {}
        self.used: set[str] = set()
        self.loads: list[tuple[str, int]] = []
        self.exported: set[str] = set()
        for node in ast.walk(tree):
            self._collect(node)
        self.visit(tree)

    def _collect(self, node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.defined.add(node.name)
            if not isinstance(node, ast.ClassDef):
                a = node.args
                for arg in a.posonlyargs + a.args + a.kwonlyargs + ([a.vararg] if a.vararg else []) + ([a.kwarg] if a.kwarg else []):
                    self.defined.add(arg.arg)
        elif isinstance(node, ast.Lambda):
            a = node.args
            for arg in a.posonlyargs + a.args + a.kwonlyargs + ([a.vararg] if a.vararg else []) + ([a.kwarg] if a.kwarg else []):
                self.defined.add(arg.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                name = (al.asname or al.name).split(".")[0]
                self.defined.add(name)
                self.imported.setdefault(name, node.lineno)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            self.defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            self.defined.add(node.name)
        elif isinstance(node, ast.arg):
            self.defined.add(node.arg)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            self.defined.update(node.names)
        elif isinstance(node, ast.MatchAs) and node.name:
            self.defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)):
                    self.exported.update(e.value for e in node.value.elts if isinstance(e, ast.Constant))

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load):
            self.used.add(node.id)
            self.loads.append((node.id, node.lineno))

    def visit_Attribute(self, node):
        self.generic_visit(node)


def check(path: pathlib.Path) -> list[str]:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    sc = Scope(tree)
    out = []
    string_names = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    for name, line in sc.imported.items():
        if name not in sc.used and name not in sc.exported and name not in string_names and path.name != "__init__.py" and name != "annotations":
            out.append(f"{path}:{line}: unused import '{name}'")
    for name, line in sc.loads:
        if name not in sc.defined:
            out.append(f"{path}:{line}: undefined name '{name}'")
    for n in ast.walk(tree):
        if isinstance(n, ast.ExceptHandler) and n.type is None:
            out.append(f"{path}:{n.lineno}: bare 'except:'")
    return out


def main(argv: list[str]) -> int:
    files = [pathlib.Path(a) for a in argv] or sorted(p for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts)
    problems = [msg for f in files for msg in check(f)]
    for p in problems:
        print(p)
    print(f"{len(files)} files checked, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
