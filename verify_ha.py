"""Run the integration fixtures with an already installed HA Docker image, offline."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile

from build_release import COMPONENT, FILES, check_source_archive, runtime_files, verified_files


ROOT = Path(__file__).resolve().parent
CHECKS = {
    "unit": ["-m", "unittest", "discover"],
    "startup": ["test_heating.py"],
    "config": ["verify_config_flow.py"],
    "marketplace": ["verify_marketplace.py"],
    "arrival": ["test_arrival_ha.py", "--scratch", "/evidence/ha-fixture"],
    "cold": ["test_cold_ha.py"],
    "humidifier": ["test_humidifier_ha.py"],
    "panel": ["test_panel_ha.py"],
}


def sources():
    return sorted([*(COMPONENT / name for name in FILES), *ROOT.glob("test_*.py"),
                   ROOT / "verify_config_flow.py", ROOT / "verify_marketplace.py",
                   ROOT / "hacs.json", ROOT / "README.md", ROOT / "build_release.py",
                   ROOT / "forecast_backtest.py", ROOT / "forecast_shadow.py",
                   ROOT / "replay_balance.py", ROOT / "bedroom_heat.example.yaml"])


def archive(package=None, source_archive=None):
    """Only code, tests and the example. No host configuration or directory mounts."""
    runtime = verified_files(package) if package else None
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        if source_archive:
            data = source_archive.read_bytes()
            check_source_archive(BytesIO(data), runtime or runtime_files())
            info = tarfile.TarInfo("source.zip")
            info.size = len(data)
            tar.addfile(info, BytesIO(data))
        for path in sources():
            if not path.is_file() or path.resolve() != path:
                raise ValueError(f"Expected a regular project file: {path.name}")
            if runtime is not None and path.is_relative_to(COMPONENT):
                data = runtime[path.relative_to(COMPONENT).as_posix()]
                info = tarfile.TarInfo(path.relative_to(ROOT).as_posix())
                info.size = len(data)
                tar.addfile(info, BytesIO(data))
            else:
                tar.add(path, arcname=path.relative_to(ROOT), recursive=False)
    return stream.getvalue()


def command(image, checks, *, store_archive=False):
    runner = """
import os, subprocess, sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as tar:
    tar.extractall("/src", filter="data")
os.chdir("/src")
for name, args in checks:
    print("Running", name, flush=True)
    subprocess.run([sys.executable, "-B", *args], check=True)
    print("Passed", name, flush=True)
"""
    selected = [(name, CHECKS[name] + (["--archive", "source.zip"] if store_archive and name == "marketplace" else []))
                for name in checks]
    return ["docker", "run", "--rm", "--pull", "never", "--network", "none", "-i",
            "--tmpfs", "/config:rw,size=128m", "--tmpfs", "/src:rw,size=32m",
            "--tmpfs", "/evidence:rw,size=256m", "--tmpfs", "/tmp:rw,size=256m",
            "--entrypoint", "python3", image, "-B", "-c", f"checks = {selected!r}\n{runner}"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Local Home Assistant image tag or digest")
    parser.add_argument("--package", type=Path, help="Use the validated release ZIP as the integration")
    parser.add_argument("--source-archive", type=Path, help="Test the tracked project ZIP in Marketplace")
    parser.add_argument("--only", nargs="+", choices=CHECKS, help="Default runs every check")
    args = parser.parse_args()
    if not args.image or args.image.startswith("-"):
        parser.error("Expected a local Docker image")
    cmd = command(args.image, args.only or CHECKS, store_archive=bool(args.source_archive))
    raise SystemExit(subprocess.run(cmd, input=archive(args.package, args.source_archive)).returncode)
