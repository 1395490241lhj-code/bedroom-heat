"""Release packages must stay immutable and match the source used by the store."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import build_release as release


class ReleaseTests(unittest.TestCase):
    def build(self, folder, *args):
        return subprocess.run([sys.executable, "-B", str(release.ROOT / "build_release.py"),
                               "--output", str(folder), *args], capture_output=True, text=True)

    def test_repeatable_build_never_replaces_different_bytes_or_checksum(self):
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            for name in (release.ASSET, "SHA256SUMS"):
                with self.subTest(existing=name):
                    existing = dest / name
                    existing.write_bytes(b"previous build")
                    result = self.build(dest)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual({f.name: f.read_bytes() for f in dest.iterdir()}, {name: b"previous build"})
                    existing.unlink()
            for _ in range(2):
                result = self.build(dest)
                self.assertEqual(result.returncode, 0, result.stderr)
                digest = sha256((dest / release.ASSET).read_bytes()).hexdigest()
                self.assertEqual((dest / "SHA256SUMS").read_text(), f"{digest}  bedroom_heat.zip\n")

    def test_store_source_must_match_package_including_unlisted_files(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / "source.zip"
            output = Path(folder) / "out"
            for change in ("extra", "missing", "modified", "intact"):
                with self.subTest(change=change):
                    prefix = "repo-abc/custom_components/bedroom_heat/"
                    with ZipFile(source, "w") as archive:
                        archive.writestr("repo-abc/README.md", b"Test")
                        for name, data in release.runtime_files().items():
                            if name == "sensor.py":
                                if change == "missing":
                                    continue
                                if change == "modified":
                                    data += b"\n"
                            archive.writestr(prefix + name, data)
                        if change == "extra":
                            archive.writestr(prefix + "forgotten.py", b"")
                    result = self.build(output, "--source-archive", str(source))
                    if change == "intact":
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse(output.exists())
