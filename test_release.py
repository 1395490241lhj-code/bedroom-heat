"""Release packages must stay immutable and match the source used by the store."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import build_release as release


class ReleaseTests(unittest.TestCase):
    def test_packaging_rejects_mismatched_placeholders_and_invalid_entity_labels(self):
        for change in ("placeholder", "state", "name", "key"):
            files = release.runtime_files()
            for name in ("translations/en.json", "strings.json", "translations/zh-Hans.json"):
                labels = json.loads(files[name])
                control = labels["entity"]["select"]["control"]
                if change == "placeholder" and name == "translations/zh-Hans.json":
                    labels["options"]["step"]["comfort"]["description"] = "{wrong_key}"
                elif change == "state":
                    control["state"]["paused"] = ""
                elif change == "name":
                    del control["name"]
                elif change == "key":
                    control["state"]["Bad Key"] = "Invalid"
                files[name] = json.dumps(labels).encode()
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.check_metadata(files)

    def test_a_missing_options_label_or_priority_translation_blocks_packaging(self):
        for section, key in (("options", "manual_minutes"), ("selector", "living_room")):
            files = release.runtime_files()
            name = "translations/zh-Hans.json"
            labels = json.loads(files[name])
            if section == "options":
                del labels["options"]["step"]["comfort"]["data"][key]
            else:
                del labels["selector"]["priority"]["options"][key]
            files[name] = json.dumps(labels).encode()
            with self.subTest(key=key), self.assertRaises(ValueError):
                release.check_metadata(files)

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
