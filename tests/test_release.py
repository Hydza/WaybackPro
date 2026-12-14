"""The release package: the ZIP that people download from GitHub Releases, and its notes."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from waybackpro import __version__  # noqa: E402

_spec = importlib.util.spec_from_file_location("build_release", ROOT / ".github" / "build_release.py")
build_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_release)

_spec = importlib.util.spec_from_file_location("pypi_readme", ROOT / ".github" / "pypi_readme.py")
pypi_readme = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pypi_readme)

REPO = os.environ.get("GITHUB_REPOSITORY", "example/project")
build_release.REPO = pypi_readme.REPO = REPO


@unittest.skipUnless(shutil.which("git") and (ROOT / ".git").exists(), "needs a git checkout")
class TestReleasePackage(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_zip_holds_only_what_is_needed_to_run_it(self):
        zip_path, _ = build_release.build(f"v{__version__}", self.out)
        self.assertEqual(zip_path.name, f"WaybackPro-{__version__}.zip")
        names = zipfile.ZipFile(zip_path).namelist()
        top = f"WaybackPro-{__version__}/"
        self.assertTrue(all(n.startswith(top) for n in names), "everything inside one folder")
        for needed in ("wayback.py", "WAYBACK.bat", "wayback.sh", "waybackpro/cli.py",
                       "waybackpro/aliases.py", "waybackpro/reposts.py", "waybackpro/reuse.py",
                       "waybackpro/assets/atkinson-hyperlegible-next-latin.woff2", "LICENSE", "README.md"):
            self.assertIn(top + needed, names)
        for name in names:
            self.assertFalse(name.startswith((top + "tests/", top + "docs/", top + ".github/")), name)
            self.assertNotIn("__pycache__", name)

    def test_zip_readmes_link_to_tracked_screenshots_at_the_packaged_commit(self):
        package, _ = build_release.build(f"v{__version__}", self.out)
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        raw = f"https://raw.githubusercontent.com/{REPO}/{revision}/"
        tracked = set(build_release.tracked_files())
        with zipfile.ZipFile(package) as archive:
            for readme in ("README.md", "README.es.md"):
                with self.subTest(readme=readme):
                    source = (ROOT / readme).read_text(encoding="utf-8")
                    images = re.findall(r'(?:\]\(|src=")(docs/img/[^")]+)', source)
                    self.assertTrue(images)
                    packaged = archive.read(f"{package.stem}/{readme}").decode("utf-8")
                    self.assertNotRegex(packaged, r'(?:\]\(|src=")docs/img/')
                    for image in images:
                        self.assertIn(image, tracked)
                        self.assertIn(raw + image, packaged)
                    self.assertIn("](LICENSE)", packaged)

    def test_local_document_links_resolve_inside_the_zip(self):
        package, _ = build_release.build(f"v{__version__}", self.out)
        with zipfile.ZipFile(package) as archive:
            names = set(archive.namelist())
            for name in sorted(names):
                if not name.endswith(".md"):
                    continue
                text = archive.read(name).decode("utf-8")
                # Section anchors are local to the document. Only check the file part.
                for link in re.findall(r'\]\((?!https?://|mailto:)([^)\s]+)\)', text):
                    target = link.partition("#")[0]
                    if target:
                        self.assertIn(f"{package.stem}/{target}", names, f"{name} links to {link}")

    def test_notes_are_this_version_of_the_changelog(self):
        _, notes = build_release.build(f"v{__version__}", self.out)
        text = notes.read_text(encoding="utf-8")
        # Compare to the exact section rather than requiring wording from a particular release.
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## [{__version__}] - ", changelog)
        section = changelog.split(f"## [{__version__}] - ", 1)[1].split("\n", 1)[1]
        expected = section.split("\n## [", 1)[0].split("\n[", 1)[0].strip()
        self.assertTrue(expected)
        self.assertEqual(text, expected + "\n")

    def test_unpacked_launcher_reports_the_tagged_version(self):
        package, _ = build_release.build(f"v{__version__}", self.out)
        with zipfile.ZipFile(package) as archive:
            archive.extractall(self.out)
        # Ignore packages installed on the runner so a missing module cannot go unnoticed.
        result = subprocess.run([sys.executable, "-I", "-S", "wayback.py", "--version"],
                                cwd=self.out / package.stem, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().split()[-1], __version__)

    def test_tag_must_match_the_program_version(self):
        with self.assertRaises(SystemExit):
            build_release.build("v0.0.1", self.out)


class TestPypiReadme(unittest.TestCase):
    """PyPI shows README.md away from the repository, so its relative links must point to GitHub."""

    def convert(self, text):
        return pypi_readme.absolute_links(text, "v9.9.9")

    def test_images_load_from_the_tagged_files(self):
        self.assertEqual(self.convert("![Gallery](docs/img/a.jpg)"),
                         f"![Gallery](https://raw.githubusercontent.com/{REPO}/v9.9.9/docs/img/a.jpg)")
        self.assertEqual(self.convert('<img src="docs/img/b.png" width="720">'),
                         f'<img src="https://raw.githubusercontent.com/{REPO}/v9.9.9/docs/img/b.png" width="720">')

    def test_documents_open_on_github(self):
        self.assertEqual(self.convert("[License](LICENSE) · [Español](README.es.md)"),
                         f"[License](https://github.com/{REPO}/blob/v9.9.9/LICENSE) · "
                         f"[Español](https://github.com/{REPO}/blob/v9.9.9/README.es.md)")

    def test_section_links_open_the_readme_on_github(self):
        self.assertEqual(self.convert("[Install](#install)"),
                         f"[Install](https://github.com/{REPO}/blob/v9.9.9/README.md#install)")

    def test_absolute_links_and_code_are_left_alone(self):
        text = ("[CI](https://github.com/x) <a href=\"https://y\">y</a> [m](mailto:a@b.c)\n"
                "```bash\npython wayback.py all -u some_user\n```\n")
        self.assertEqual(self.convert(text), text)

    def test_the_real_readme_keeps_no_relative_link(self):
        text = self.convert((ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertNotRegex(text, r'\]\((?!https?://|mailto:)[^)]+\)')
        self.assertNotRegex(text, r'(?:src|href)="(?!https?://|mailto:)')


if __name__ == "__main__":
    unittest.main()
