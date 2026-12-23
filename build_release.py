"""Build and verify a reproducible flat ZIP from an explicit runtime allowlist."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
COMPONENT = ROOT / "custom_components" / "bedroom_heat"
FILES = (
    "__init__.py", "boost.py", "button.py", "cold_policy.py", "config.py", "config_flow.py",
    "controls.py", "datetime.py", "explain.py", "home_humidity.py", "humidifier_control.py", "humidifier_core.py", "humidity_policy.py",
    "learning.py", "night.py", "number.py", "observations.py", "policy.py", "preferences.py", "presence.py", "presentation.py",
    "records.py", "refill.py", "select.py", "sensor.py", "settings.py", "thermostat.py", "water_learning.py", "manifest.json", "panel.js", "strings.json",
    "translations/en.json", "translations/zh-Hans.json", "brand/icon.png", "brand/icon@2x.png",
)
ASSET = "bedroom_heat.zip"


def runtime_files():
    files = {}
    for name in sorted(FILES):
        path = COMPONENT / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Missing or unsafe runtime file: {name}")
        data = path.read_bytes()
        if name.endswith(".py"):
            compile(data, name, "exec")
        elif name.endswith(".json"):
            json.loads(data)
        elif name.endswith(".js"):
            data.decode()
        else:
            side = 512 if "@2x" in name else 256
            if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[16:24] != side.to_bytes(4, "big") * 2:
                raise ValueError(f"Invalid icon: {name}")
        files[name] = data
    return files


def check_metadata(files):
    info = json.loads(files["manifest.json"])
    hacs = json.loads((ROOT / "hacs.json").read_bytes())
    version = info["version"]
    if (info["domain"] != COMPONENT.name or not info.get("config_flow") or not info.get("single_config_entry")
            or info["name"] != hacs["name"] or not info.get("codeowners")
            or not info.get("documentation") or not info.get("issue_tracker")
            or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+(?:b[0-9]+)?", version)):
        raise ValueError("Check repository and integration metadata")
    if files["translations/en.json"] != files["strings.json"]:
        raise ValueError("English translation and strings.json differ")

    def labels(node, path=()):
        if isinstance(node, dict) and node:
            for key, item in node.items():
                if not re.fullmatch(r"[a-z0-9_-]+", key):
                    raise ValueError(f"Invalid translation key: {key}")
                yield from labels(item, (*path, key))
        elif isinstance(node, str) and node.strip():
            yield path, tuple(sorted(re.findall(r"\{([^{}]+)\}", node)))
        else:
            raise ValueError(f"Empty or invalid translation: {'.'.join(path)}")

    expected = dict(labels(json.loads(files["strings.json"])))
    if expected.get(("options", "step", "comfort", "description")) != ("preheat_cap",):
        raise ValueError("Missing comfort form preheat ceiling")
    for language in ("en", "zh-Hans"):
        translations = json.loads(files[f"translations/{language}.json"])
        if dict(labels(translations)) != expected:
            raise ValueError(f"Missing or unexpected {language} translation")
        for domain, entities in translations.get("entity", {}).items():
            for key, entity in entities.items():
                if "name" not in entity or (domain in ("select", "sensor") and "state" not in entity):
                    raise ValueError(f"Check {language} entity translation: {domain}.{key}")
        config = translations["config"]
        for step in ("user", "reconfigure"):
            keys = {"thermostat", "bedroom_sensor", "living_sensor", "weather", "erv_switch", "humidifier",
                    "bedroom_humidity_sensor", "away_humidity_floor", "away_manual_mode", "water_level_sensor", "refill_notification",
                    "home_humidity_boost", "humidity_return", "water_learning", "refill_notify",
                    "preheat_cap", "localized_entities"}
            if step == "user":
                keys.add("reuse_helpers")
            if set(config["step"][step]["data"]) != keys:
                raise ValueError(f"Check {language} {step} translations")
    return version


def build(files):
    # Storing these small files uncompressed makes hashes independent of zlib and OS.
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return stream.getvalue()


def verified_files(archive):
    expected = runtime_files()
    with ZipFile(archive) as package:
        if package.namelist() != sorted(FILES) or package.testzip():
            raise ValueError("Unexpected ZIP layout or CRC error")
        files = {name: package.read(name) for name in FILES}
        if files != expected:
            raise ValueError("ZIP contents do not match the tested source")
    return files


def check_source_archive(archive, files):
    """Compare the entire tracked component under a GitHub-style top-level directory."""
    with ZipFile(archive) as source:
        actual = {}
        for item in source.infolist():
            prefix, _, path = item.filename.partition("/")
            if not path.startswith("custom_components/") or item.is_dir():
                continue
            if not prefix or path in actual:
                raise ValueError("Ambiguous component path in source archive")
            actual[path] = source.read(item)
    if actual != {f"custom_components/bedroom_heat/{name}": data for name, data in files.items()}:
        raise ValueError("Source archive and release ZIP contain different component files")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Default: dist/<version>")
    parser.add_argument("--version", help="Require a matching manifest version")
    parser.add_argument("--source-archive", type=Path, help="Check the exact Git source ZIP used by the store")
    args = parser.parse_args()
    files = runtime_files()
    version = check_metadata(files)
    if args.version and version != args.version:
        parser.error("Version mismatch")
    if args.source_archive:
        check_source_archive(args.source_archive, files)
    output = args.output or ROOT / "dist" / version
    payload = build(files)
    verified_files(BytesIO(payload))
    digest = hashlib.sha256(payload).hexdigest()
    artifacts = {output / ASSET: payload, output / "SHA256SUMS": f"{digest}  {ASSET}\n".encode()}
    if output.is_symlink():
        parser.error("Refusing to write to a symlink")
    output.mkdir(parents=True, exist_ok=True)
    for target, content in artifacts.items():
        if target.is_symlink() or (target.exists() and (not target.is_file() or target.read_bytes() != content)):
            parser.error(f"Refusing to replace {target}. Use a new version or a separate output directory.")
    for target, content in artifacts.items():
        if not target.exists():
            with target.open("xb") as handle:
                handle.write(content)
    print(f"Bedroom Heat {version}, {len(files)} files, {len(payload)} bytes, SHA-256 {digest}")


if __name__ == "__main__":
    main()
