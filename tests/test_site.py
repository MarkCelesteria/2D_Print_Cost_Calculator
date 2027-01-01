import hashlib
from pathlib import Path
import tempfile
import unittest

from tools.build_site import build, REPO, SETUP


class InstallerSiteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "site"
        self.installer = Path(tmp.name) / SETUP
        data = b"MZ page test fixture"
        self.installer.write_bytes(data)
        self.sha = hashlib.sha256(data).hexdigest()
        self.url = f"{REPO}/releases/download/v9.8.7/{SETUP}"
        self.asset = dict(name=SETUP, state="uploaded", size=len(data),
                          browser_download_url=self.url, digest=f"sha256:{self.sha}")
        self.release = dict(tag_name="v9.8.7", draft=False, prerelease=False, assets=[self.asset])

    def test_version_size_checksum_and_link_match_one_release(self):
        build(self.release, self.installer, self.output)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'href="{self.url}"', html)
        self.assertIn("v9.8.7", html)
        self.assertIn(self.sha, html)
        self.assertNotIn("{{", html)
        self.assertEqual((self.output / (SETUP + ".sha256")).read_text().strip(), f"{self.sha}  {SETUP}")
        self.assertFalse((self.output / SETUP).exists())

    def test_fail_closed_on_incomplete_or_changed_release(self):
        for change in ({"draft": True}, {"prerelease": True}, {"assets": []},
                       {"tag_name": "v9.8.7-preview"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build(dict(self.release, **change), self.installer, self.output)
        for change in ({"state": "pending"}, {"size": 0}, {"digest": "sha256:000"},
                       {"browser_download_url": "https://example.com/setup.exe"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build(dict(self.release, assets=[dict(self.asset, **change)]), self.installer, self.output)
        self.assertFalse(self.output.exists())
