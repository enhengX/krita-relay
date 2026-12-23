import ast
from pathlib import Path


def test_bridge_no_pydantic():
    for source in (Path(__file__).resolve().parents[2] / 'bridge').rglob('*.py'):
        for node in ast.walk(ast.parse(source.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or '']
            else:
                continue
            assert not any(
                name.startswith(('pydantic', 'contract.registry', 'numpy', 'cv2', 'krita_relay', 'PyQt6'))
                for name in names
            ), source
