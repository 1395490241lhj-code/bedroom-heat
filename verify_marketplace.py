"""Offline Marketplace 2026.11.3 contract test. No GitHub credentials or HA profile."""
import argparse
import asyncio
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

from homeassistant.components.marketplace.repositories.base import RepositoryArchive, RepositoryManifest
from homeassistant.components.marketplace.repositories.integration import IntegrationRepository

from build_release import ROOT, runtime_files


def fixture():
    """Use GitHub archive layout when testing before the first public upload."""
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in ("README.md", "hacs.json"):
            archive.writestr(f"project-main/{name}", (ROOT / name).read_bytes())
        for name, data in runtime_files().items():
            archive.writestr(f"project-main/custom_components/bedroom_heat/{name}", data)
    return stream.getvalue()


async def check(content):
    source = RepositoryArchive(content)
    with TemporaryDirectory(prefix="bedroom-marketplace-") as directory:
        manager = SimpleNamespace(core=SimpleNamespace(config_path=directory),
                                  hass=SimpleNamespace(async_add_executor_job=asyncio.to_thread))
        repo = IntegrationRepository(manager, "example/bedroom-heat")
        hacs = json.loads(source.read("hacs.json"))
        repo.repository_manifest = RepositoryManifest.from_dict(hacs)
        assert repo.repository_manifest.manifest == hacs
        assert not repo.repository_manifest.zip_release and source.read("README.md")
        repo.tree = source.tree
        repo.treefiles = [file.path for file in repo.tree]
        assert repo.try_resolve_content()
        assert repo.content.path.remote == "custom_components/bedroom_heat"
        info = json.loads(source.read(repo.content.path.remote + "/manifest.json"))
        repo._use_integration_manifest(info)
        assert repo.data.domain == "bedroom_heat" and repo.data.config_flow and repo.validate.success
        assert repo.display_name == "Bedroom Heat"
        repo.content.path.local = repo.localpath
        await repo._async_extract_archive(source)
        await repo.async_check_written_content()
        path = Path(directory) / repo.content.path.remote
        actual = {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob("*") if p.is_file()}
        assert actual == runtime_files(), "Marketplace contents differ from the validated ZIP"
        print(f"PASS Marketplace structure, discovery, extraction and manifest: {len(actual)} files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="GitHub source archive for the exact release")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    asyncio.run(check(args.archive.read_bytes() if args.archive else fixture()))
