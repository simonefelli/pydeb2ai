"""v1.0.51: the source stays documented (every module, class and function has a docstring)."""
import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pydeb2ai"


class TestSourceDocumented(unittest.TestCase):
    def test_every_definition_has_a_docstring(self):
        missing = []
        for path in sorted(SRC.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if not ast.get_docstring(tree):
                missing.append(f"{path.name}: module")
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if not ast.get_docstring(node):
                        missing.append(f"{path.name}:{node.lineno} {node.name}")
        self.assertEqual(missing, [], "add a docstring to: " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
