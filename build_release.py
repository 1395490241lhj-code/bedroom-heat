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
    "controls.py", "datetime.py", "humidifier_control.py", "humidifier_core.py", "humidity_policy.py",
    "night.py", "number.py", "observations.py", "policy.py", "presence.py", "records.py", "select.py",
    "sensor.py", "settings.py", "manifest.json", "strings.json",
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
    for language in ("en", "zh-Hans"):
        config = json.loads(files[f"translations/{language}.json"])["config"]
        for step in ("user", "reconfigure"):
            keys = {"thermostat", "bedroom_sensor", "living_sensor", "weather", "erv_switch", "humidifier",
                    "preheat_cap"}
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Default: dist/<version>")
    parser.add_argument("--version", help="Require a matching manifest version")
    args = parser.parse_args()
    files = runtime_files()
    version = check_metadata(files)
    if args.version and version != args.version:
        parser.error("Version mismatch")
    output = args.output or ROOT / "dist" / version
    payload = build(files)
    verified_files(BytesIO(payload))
    output.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()
    for name, content in ((ASSET, payload), ("SHA256SUMS", f"{digest}  {ASSET}\n".encode())):
        target = output / name
        if target.is_symlink():
            raise ValueError("Refusing to overwrite a symlink")
        target.write_bytes(content)
    print(f"Bedroom Heat {version}, {len(files)} files, {len(payload)} bytes, SHA-256 {digest}")


if __name__ == "__main__":
    main()
