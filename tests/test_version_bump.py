"""The release version check in .github/scripts/version_bump.py, run in-process."""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("version_bump", REPO / ".github" / "scripts" / "version_bump.py")
version_bump = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(version_bump)


class Check(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _pyproject(self, name: str, version: str) -> Path:
        path = self.dir / f"{name}.toml"
        path.write_text(f'[project]\nname = "voice"\nversion = "{version}"\n')
        return path

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = version_bump.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_raised_version_passes(self):
        code, out, _ = self._main("check", str(self._pyproject("a", "0.2.0")), str(self._pyproject("b", "0.3.0")))
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "version 0.2.0 -> 0.3.0")

    def test_an_unchanged_version_fails_and_says_how_to_raise_it(self):
        code, _, err = self._main("check", str(self._pyproject("a", "0.3.0")), str(self._pyproject("b", "0.3.0")))
        self.assertEqual(code, 1)
        self.assertIn("uv version --bump stable", err)

    def test_versions_compare_as_numbers_not_text(self):
        # As text "0.10.0" sorts below "0.9.0".
        code, _, _ = self._main("check", str(self._pyproject("a", "0.9.0")), str(self._pyproject("b", "0.10.0")))
        self.assertEqual(code, 0)
        code, _, _ = self._main("check", str(self._pyproject("a", "0.10.0")), str(self._pyproject("b", "0.9.9")))
        self.assertEqual(code, 1)

    def test_a_version_in_neither_form_is_refused(self):
        code, _, err = self._main("show", str(self._pyproject("a", "1.0.0rc1")))
        self.assertEqual(code, 2)
        self.assertIn("not MAJOR.MINOR.PATCH", err)

    def test_a_release_pr_must_carry_a_final_version(self):
        code, _, err = self._main("check", str(self._pyproject("a", "0.4.1")), str(self._pyproject("b", "0.4.2.dev1")))
        self.assertEqual(code, 1)
        self.assertIn("uv version --bump stable", err)
        self.assertIn("uv version --bump minor", err)

    def test_the_stable_bump_of_a_dev_release_passes_against_main(self):
        code, out, _ = self._main("check", str(self._pyproject("a", "0.4.2")), str(self._pyproject("b", "0.5.0")))
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "version 0.4.2 -> 0.5.0")

    def test_develop_must_carry_a_dev_release(self):
        code, out, _ = self._main("check-dev", str(self._pyproject("a", "0.5.0.dev1")))
        self.assertEqual(code, 0)
        self.assertIn("0.5.0.dev1 is a dev release", out)
        code, _, err = self._main("check-dev", str(self._pyproject("b", "0.5.0")))
        self.assertEqual(code, 1)
        self.assertIn("uv version --bump patch --bump dev", err)
        self.assertNotIn("--bump minor --bump dev", err)

    def test_a_dev_release_sorts_before_its_final_version(self):
        pairs = (("a", "0.5.0.dev1"), ("b", "0.5.0"))
        dev, final = (version_bump.read_version(self._pyproject(n, v)) for n, v in pairs)
        self.assertLess(dev, final)
        self.assertEqual(str(dev), "0.5.0.dev1")

    def test_a_missing_file_is_refused_by_name(self):
        code, _, err = self._main("show", str(self.dir / "nope.toml"))
        self.assertEqual(code, 2)
        self.assertIn("nope.toml", err)

    def test_show_reads_the_repo_version(self):
        code, out, _ = self._main("show", str(REPO / "pyproject.toml"))
        self.assertEqual(code, 0)
        self.assertRegex(out.strip(), r"^\d+\.\d+\.\d+(\.dev\d+)?$")


if __name__ == "__main__":
    unittest.main()
