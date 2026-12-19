"""Every Lambda source file must compile without warnings (a SyntaxWarning prints on every cold start)."""
import pathlib
import unittest
import warnings

INGEST_DIR = pathlib.Path(__file__).resolve().parents[1] / "lambda" / "ingest"


class NoSyntaxWarningsTest(unittest.TestCase):
    def test_ingest_sources_compile_cleanly(self):
        problems = []
        for path in sorted(INGEST_DIR.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                try:
                    compile(source, str(path), "exec")
                except (SyntaxWarning, DeprecationWarning, SyntaxError) as exc:
                    problems.append(f"{path}:{getattr(exc, 'lineno', '?')}: {exc}")
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
