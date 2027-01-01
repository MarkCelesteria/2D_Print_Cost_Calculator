"""Build the static download page from a verified Windows release."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys


REPO = "https://github.com/MarkCelesteria/2D_Print_Cost_Calculator"
SETUP = "PrintCostCalculator-Setup.exe"
SITE = Path(__file__).resolve().parents[1] / "site"


def build(release, installer, output):
    tag = release["tag_name"]
    if release["draft"] or release["prerelease"] or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Expected a published stable version")
    asset, = [a for a in release["assets"] if a["name"] == SETUP and a["state"] == "uploaded"]
    url = f"{REPO}/releases/download/{tag}/{SETUP}"
    size = installer.stat().st_size
    if asset["browser_download_url"] != url or size != asset["size"]:
        raise ValueError("Installer URL or file size differs from the release")
    sha = hashlib.sha256()
    with installer.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Expected a Windows executable")
        stream.seek(0)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    if "sha256:" + sha.hexdigest() != asset["digest"]:
        raise ValueError("Installer checksum differs from the release")
    values = {"REPO": REPO, "TAG": tag, "DOWNLOAD": url, "SHA256": sha.hexdigest(),
              "SIZE": f"{size / 1_000_000:.1f} MB", "FILENAME": SETUP}
    template = (SITE / "index.html").read_text(encoding="utf-8")
    html = re.sub(r"\{\{([A-Z0-9]+)\}\}", lambda m: values[m[1]], template)
    output.mkdir(exist_ok=True, parents=True)
    (output / "index.html").write_text(html, encoding="utf-8")
    for name in ("site.css", "printer.svg"):
        shutil.copyfile(SITE / name, output / name)
    (output / (SETUP + ".sha256")).write_text(f"{sha.hexdigest()}  {SETUP}\n", encoding="ascii")
    print(f"Built download page for {tag} ({size} bytes, SHA-256 {sha.hexdigest()})")


if __name__ == "__main__":
    metadata, setup, destination = map(Path, sys.argv[1:])
    build(json.loads(metadata.read_text(encoding="utf-8-sig")), setup, destination)
