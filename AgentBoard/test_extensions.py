"""The application never searches for arbitrary adapters in other directories."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class HostExtensions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.addons = self.root / "local_addons"
        (self.root / "extensions.py").write_bytes(Path(__file__).with_name("extensions.py").read_bytes())
        other = self.root / "unrelated" / "local_addons"
        other.mkdir(parents=True)
        (other / "__init__.py").write_text('raise AssertionError("unexpected import")', "utf8")

    def load(self, *, shadow=False):
        paths = [str(self.root), str(self.root / "unrelated")]
        if shadow:
            paths.reverse()
        script = (f"import sys; sys.path[:0] = {paths!r}; "
                  "from extensions import local; print(local.value if local else 'none')")
        return subprocess.run([sys.executable, "-I", "-X", "utf8", "-B", "-c", script], cwd=self.root,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf8", timeout=15)

    def test_uninstalled_does_not_import_a_package_on_the_search_path(self):
        result = self.load()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "none")

    def test_only_the_adjacent_package_is_allowed_and_incomplete_installs_stop(self):
        self.addons.mkdir()
        (self.addons / "__init__.py").write_text("", encoding="utf8")
        self.assertIn("RuntimeError", self.load().stderr)
        (self.addons / "plugin.py").write_text("value = 'local'", "utf8")
        self.assertIn("RuntimeError", self.load(shadow=True).stderr)
        result = self.load()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "local")
