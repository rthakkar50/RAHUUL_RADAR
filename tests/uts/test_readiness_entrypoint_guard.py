"""Prevent production code from selecting the legacy UTS readiness entry point."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = 'strategy.uts.market_readiness'
LEGACY = 'UTSMarketReadinessEngine'


def legacy_references(source, filename='<source>'):
    tree = ast.parse(source, filename=filename)
    module_aliases = set()
    import_module_aliases = set()
    importlib_aliases = set()
    builtin_import_aliases = {'__import__'}
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == MODULE:
            for alias in node.names:
                if alias.name in (LEGACY, '*'):
                    findings.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module == 'importlib':
            for alias in node.names:
                if alias.name == 'import_module':
                    import_module_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == MODULE:
                    module_aliases.add(alias.asname or MODULE)
                if alias.name == 'importlib':
                    importlib_aliases.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in builtin_import_aliases:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    builtin_import_aliases.add(target.id)
        if isinstance(node, ast.Call):
            fn = node.func
            dynamic = (isinstance(fn, ast.Name) and fn.id in import_module_aliases or isinstance(fn, ast.Attribute) and fn.attr == 'import_module' and isinstance(fn.value, ast.Name) and fn.value.id in importlib_aliases)
            literal_module_import = (isinstance(fn, ast.Name) and fn.id in builtin_import_aliases
                and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == MODULE)
            if (dynamic or literal_module_import) and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == MODULE:
                findings.append((node.lineno, 'dynamic readiness import; review manually'))
            if isinstance(fn, ast.Name) and fn.id == 'getattr' and any(isinstance(arg, ast.Constant) and arg.value == LEGACY for arg in node.args):
                findings.append((node.lineno, 'dynamic legacy lookup; review manually'))
        if not isinstance(node, ast.Attribute) or node.attr != LEGACY:
            continue
        parts = []
        value = node.value
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if isinstance(value, ast.Name):
            parts.append(value.id)
            if '.'.join(reversed(parts)) in module_aliases:
                findings.append((node.lineno, LEGACY))
    return sorted(set(findings))


class ReadinessEntrypointGuardTests(unittest.TestCase):
    def test_detects_direct_alias_star_and_module_access(self):
        for source in (
            'from strategy.uts.market_readiness import UTSMarketReadinessEngine',
            'from strategy.uts.market_readiness import UTSMarketReadinessEngine as Legacy',
            'from strategy.uts.market_readiness import *',
            'import strategy.uts.market_readiness as readiness\nreadiness.UTSMarketReadinessEngine()',
            'import strategy.uts.market_readiness\nstrategy.uts.market_readiness.UTSMarketReadinessEngine()',
        ):
            with self.subTest(source=source):
                self.assertTrue(legacy_references(source))

    def test_detects_literal_dynamic_import_and_lookup(self):
        for source in (
            "import importlib\nimportlib.import_module('strategy.uts.market_readiness')",
            "from importlib import import_module as load\nload('strategy.uts.market_readiness')",
            "__import__('strategy.uts.market_readiness')",
            "load_module = __import__\nload_module('strategy.uts.market_readiness')",
            "getattr(module, 'UTSMarketReadinessEngine')",
        ):
            with self.subTest(source=source):
                self.assertTrue(legacy_references(source))

    def test_profiled_import_is_allowed(self):
        self.assertEqual([], legacy_references(
            'from strategy.uts.market_readiness import UTSProfiledMarketReadinessEngine\n'
            'UTSProfiledMarketReadinessEngine().evaluate_profiled()'))

    def test_production_tree_does_not_select_legacy_engine(self):
        violations = []
        for path in ROOT.rglob('*.py'):
            relative = path.relative_to(ROOT)
            if any(part in {'tests', '.venv', 'venv', 'build', 'dist', '__pycache__', '.git'} for part in relative.parts):
                continue
            if relative.as_posix() == 'strategy/uts/market_readiness.py':
                continue
            for line, name in legacy_references(path.read_bytes(), str(path)):
                violations.append(f'{relative}:{line}: {name}')
        self.assertEqual([], violations, '\n' + '\n'.join(violations))


if __name__ == '__main__':
    unittest.main()
