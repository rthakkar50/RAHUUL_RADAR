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
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == MODULE:
            for alias in node.names:
                if alias.name in (LEGACY, '*'):
                    findings.append((node.lineno, alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == MODULE:
                    module_aliases.add(alias.asname or MODULE)
    for node in ast.walk(tree):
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
