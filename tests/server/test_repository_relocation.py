"""A copied source checkout can move without Git metadata or a particular cwd."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class RepositoryRelocationTests(unittest.TestCase):
    """Start fresh interpreters before and after moving real packaged source."""

    def test_configuration_and_web_assets_follow_renamed_repository(self):
        """Resolve config from the repo and load templates after a parent rename."""
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            parent = base / "before"
            checkout = parent / "renamed server"
            shutil.copytree(source / "ioscoverage", checkout / "ioscoverage",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            (checkout / "config").mkdir()
            (checkout / "config/server.json").write_text(json.dumps({
                "schema_version": 1, "runtime_root": "../runtime"}))
            script = (
                "import json,sys;sys.path.insert(0,sys.argv[1]);"
                "from ioscoverage.server.deployment import ServerDeploymentConfiguration as D;"
                "from ioscoverage.web.pages.report import render_coverage_report_page as render;"
                "print(json.dumps([str(D.load().runtime_paths.root),"
                "len(render('10000000-0000-4000-8000-000000000001'))]))"
            )
            for name in ("before", "after"):
                if name == "after":
                    parent.rename(base / name)
                checkout = base / name / "renamed server"
                result = subprocess.run([sys.executable, "-I", "-c", script, str(checkout)],
                    cwd="/", capture_output=True, text=True, check=True)
                runtime, html_size = json.loads(result.stdout)
                self.assertEqual(runtime, str(base / name / "runtime"))
                self.assertGreater(html_size, 1000)
                self.assertFalse((base / name / "runtime").exists())
