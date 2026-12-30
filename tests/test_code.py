"""코드의 모양을 본다: 정의하지 않은 이름, 쓰지 않는 import, 서로를 읽는 모듈, README 의 파일 안내에서 빠진 파일, 내주지 않는 정적 파일.

거의 타지 않는 길의 실수는 돌려 보아도 드러나지 않는다(답을 다시 받는 길 하나에 정의하지 않은 이름이 남아 있었다).
"""
import ast
import builtins
from pathlib import Path
import re
import symtable
import unittest

from chat.web import pages

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / 'chat'
MODULES = sorted(PACKAGE.rglob('*.py'))
KNOWN = {*dir(builtins), '__file__', '__name__', '__doc__', '__path__', '__package__'}


def annotated_names(tree: ast.AST) -> set[str]:
    """타입 표기에 쓴 이름(from __future__ import annotations 때문에 symtable 에는 나오지 않는다)."""
    notes = [node.annotation for node in ast.walk(tree) if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation]
    notes += [node.returns for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns]
    return {inner.id for note in notes for inner in ast.walk(note) if isinstance(inner, ast.Name)}


def check_names(path: Path) -> tuple[set[str], set[str]]:
    """(정의하지 않은 이름, 쓰지 않는 import)."""
    source = path.read_text(encoding='utf-8')
    tree, top = ast.parse(source), symtable.symtable(source, str(path), 'exec')
    defined = {symbol.get_name() for symbol in top.get_symbols() if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()}
    used = annotated_names(tree) | {symbol.get_name() for symbol in top.get_symbols() if symbol.is_referenced()}
    inner = list(top.get_children())
    while inner:
        table = inner.pop()
        used |= {symbol.get_name() for symbol in table.get_symbols() if symbol.is_global() and symbol.is_referenced()}
        inner += table.get_children()
    used |= {name.value for node in tree.body if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == '__all__' for name in node.value.elts}
    imported = {(alias.asname or alias.name).split('.')[0] for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
                and getattr(node, 'module', '') != '__future__' for alias in node.names}
    return used - defined - KNOWN, imported - used


def modules_read(path: Path) -> set[Path]:
    """이 모듈이 맨 위에서 읽는 chat 안의 모듈들."""
    found: set[Path] = set()
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        base = path.parents[node.level - 1].joinpath(*(node.module or '').split('.'))
        for target in [base, *(base / alias.name for alias in node.names)]:
            if target.with_suffix('.py').exists():
                found.add(target.with_suffix('.py'))
            elif node.module and (target / '__init__.py').exists():      # from . import x 의 "." 은 고리로 세지 않는다
                found.add(target / '__init__.py')
    return found


class CodeTests(unittest.TestCase):
    def test_every_name_is_defined_and_every_import_is_used(self):
        for path in [*MODULES, *sorted((ROOT / 'tests').glob('*.py'))]:
            with self.subTest(str(path.relative_to(ROOT))):
                missing, unused = check_names(path)
                self.assertEqual(missing, set(), '정의하지 않은 이름')
                if path.name != '__init__.py':
                    self.assertEqual(unused, set(), '쓰지 않는 import')

    def test_modules_do_not_read_each_other_in_a_circle(self):
        reads = {path: modules_read(path) for path in MODULES}
        done: set[Path] = set()

        def follow(path: Path, trail: list[Path]) -> None:
            if path in trail:
                circle = [*trail[trail.index(path):], path]
                self.fail('서로를 읽는 모듈: ' + ' → '.join(str(step.relative_to(PACKAGE)) for step in circle))
            if path not in done:
                for target in sorted(reads.get(path, ())):
                    follow(target, [*trail, path])
                done.add(path)

        for path in MODULES:
            follow(path, [])

    def test_the_readme_tells_where_every_file_belongs(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        names = [path.name for path in [*MODULES, *(PACKAGE / 'static').iterdir()] if path.is_file() and not path.name.startswith('__')]
        self.assertEqual([name for name in sorted(names) if not re.search(rf'(?<![\w-]){re.escape(name)}', readme)], [], 'README.md 의 파일 안내에 없는 파일')

    def test_every_static_file_a_page_asks_for_is_served(self):
        asked = {name for page in (PACKAGE / 'static').glob('*.html') for name in re.findall(r'(?:src|href)="/static/([^"?]+)', page.read_text(encoding='utf-8'))}
        self.assertTrue(asked)
        self.assertEqual(asked - set(pages.STATIC_FILES), set(), 'chat/web/pages.py 의 STATIC_FILES 에 없는 파일')


if __name__ == '__main__':
    unittest.main()
