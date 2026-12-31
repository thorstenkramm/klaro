from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest

from tools.build_release import build_bundle, stage_project
from tools.release_check import check_release

ROOT = Path(__file__).parent.parent
ARCHIVE_ROOT = {
    "bin",
    "wheelhouse",
    "requirements.txt",
    "pyproject.toml",
    "uv.lock",
    "setup.py",
    "MANIFEST.in",
    "README.md",
    "LICENSE",
    "src",
    "klaro.example.toml",
    "klaro.service",
    "Caddyfile",
}


def launcher_sync_options() -> list[str]:
    # The tests install exactly as the shipped launcher does, not with a copied flag list.
    script = (ROOT / "deploy/bin/klaro").read_text().replace("\\\n", " ")
    line = next(line for line in script.splitlines() if " pip sync " in line)
    words = shlex.split(line)
    start = words.index("sync") + 1
    return words[start : words.index("--python")]


def test_launcher_installs_only_hashed_wheels() -> None:
    options = launcher_sync_options()
    assert "--require-hashes" in options
    assert options[options.index("--only-binary") + 1] == ":all:"


def sync(bundle: Path, python: Path, environment: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "uv",
            "--no-config",
            "pip",
            "sync",
            *launcher_sync_options(),
            "--python",
            str(python),
            "requirements.txt",
        ],
        cwd=bundle,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    directory = tmp_path_factory.mktemp("bundle")
    original = {name: (ROOT / name).read_bytes() for name in ("pyproject.toml", "uv.lock")}
    archive = build_bundle(ROOT, directory, "v0.1.0")
    unpacked = directory / "unpacked"
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            assert not member.name.startswith("/")
            assert ".." not in Path(member.name).parts
            assert member.isfile() or member.isdir()
        source.extractall(unpacked, filter="data")
    assert original == {name: (ROOT / name).read_bytes() for name in original}
    return unpacked


def test_bundle_layout_and_version_injection(bundle: Path) -> None:
    assert {path.name for path in bundle.iterdir()} == ARCHIVE_ROOT
    for name in (
        "bin/klaro",
        "src/klaro/static/klaro/klaro.js",
        "src/klaro/THIRD_PARTY_NOTICES.md",
        "src/klaro/static/vendor/htmx/LICENSE",
        "src/klaro/licenses/markdown-it-py.txt",
    ):
        assert (bundle / name).is_file()
    assert (bundle / "bin/klaro").stat().st_mode & 0o111
    for source, target in {
        "deploy/bin/klaro": "bin/klaro",
        "deploy/klaro.example.toml": "klaro.example.toml",
        "deploy/systemd/klaro.service": "klaro.service",
        "deploy/caddy/Caddyfile": "Caddyfile",
    }.items():
        assert (bundle / target).read_bytes() == (ROOT / source).read_bytes()
    assert not (bundle / "klaro.sysusers").exists()
    assert not any(path.name in {".git", "tmp", "__pycache__"} for path in bundle.rglob("*"))
    assert tomllib.loads((bundle / "pyproject.toml").read_text())["project"]["version"] == "0.1.0"
    before = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    after = tomllib.loads((bundle / "uv.lock").read_text())["package"]
    assert [p for p in before if p["name"] != "klaro"] == [p for p in after if p["name"] != "klaro"]
    assert next(p for p in after if p["name"] == "klaro")["version"] == "0.1.0"


def test_requirements_pin_the_bundled_wheel(bundle: Path) -> None:
    (wheel,) = (bundle / "wheelhouse").iterdir()
    assert wheel.name == "klaro-0.1.0-py3-none-any.whl"
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    lines = (bundle / "requirements.txt").read_text().strip().splitlines()
    assert lines[-1] == f"./wheelhouse/{wheel.name} --hash=sha256:{digest}"
    requirements = [line for line in lines[:-1] if line and not line.lstrip().startswith("#")]
    assert not any(line.startswith("klaro") for line in requirements)


@pytest.fixture
def virtualenv(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    environment = os.environ | {"UV_CACHE_DIR": str(tmp_path / "cache")}
    python = tmp_path / "venv/bin/python"
    subprocess.run(
        ["uv", "venv", str(python.parent.parent)], check=True, env=environment, capture_output=True
    )
    return python, environment


def test_tampered_wheel_stops_installation(
    bundle: Path, tmp_path: Path, virtualenv: tuple[Path, dict[str, str]]
) -> None:
    tampered = tmp_path / "tampered"
    shutil.copytree(bundle, tampered)
    (wheel,) = (tampered / "wheelhouse").iterdir()
    with wheel.open("ab") as stream:
        stream.write(b"\0")
    python, environment = virtualenv

    result = sync(tampered, python, environment)

    assert result.returncode != 0
    assert "hash" in result.stderr.lower()
    listed = subprocess.run(
        ["uv", "pip", "list", "--python", str(python)], check=True, capture_output=True, text=True
    )
    assert "klaro" not in listed.stdout


def test_bundle_installs_without_source_writes(
    bundle: Path, tmp_path: Path, virtualenv: tuple[Path, dict[str, str]]
) -> None:
    python, environment = virtualenv
    paths = [*bundle.rglob("*"), bundle]
    modes = {path: path.stat().st_mode & 0o777 for path in paths}
    try:
        for path in paths:
            path.chmod(0o555 if path.is_dir() else 0o444)
        installed = sync(bundle, python, environment)
        assert installed.returncode == 0, installed.stderr
        result = subprocess.run(
            [str(python), "-c", "import klaro; print(klaro.__version__)"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        )
        assert result.stdout.strip() == "0.1.0"
        packages = subprocess.run(
            ["uv", "pip", "list", "--python", str(python)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert "pytest" not in packages
        assert "ruff" not in packages
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def test_stage_injects_prerelease_version(tmp_path: Path) -> None:
    stage_project(ROOT, tmp_path / "staged", check_release("v1.2.0rc1"))
    assert (
        tomllib.loads((tmp_path / "staged/pyproject.toml").read_text())["project"]["version"]
        == "1.2.0rc1"
    )


def test_archive_readme_matches_release_version(tmp_path: Path) -> None:
    archive = build_bundle(ROOT, tmp_path, "v1.2.0rc1")
    with tarfile.open(archive) as source:
        stream = source.extractfile("README.md")
        assert stream is not None
        readme = stream.read().decode()
    assert "releases/download/v1.2.0rc1/klaro-1.2.0rc1.tar.gz" in readme
    assert "releases/download/v0.1.0/" not in readme
