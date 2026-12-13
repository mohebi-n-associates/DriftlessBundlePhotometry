import hashlib
from pathlib import Path

import pytest

from tools.release import check_release_metadata, project_version, write_sha256_manifest


def _write_release_metadata(root: Path, *, version: str = "1.2.3") -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "driftless-bundle-photometry"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "readme.md").write_text(f"**Version {version}**\n", encoding="utf-8")
    (root / "WHATS_NEW.md").write_text(
        f"## Unreleased\n\n_No unreleased changes._\n\n## {version} - 2026-09-02\n",
        encoding="utf-8",
    )


def test_release_metadata_requires_exact_tag_and_documented_version(tmp_path: Path) -> None:
    _write_release_metadata(tmp_path)

    assert project_version(tmp_path) == "1.2.3"
    assert check_release_metadata(tmp_path, "v1.2.3") == "1.2.3"

    with pytest.raises(ValueError, match="does not match"):
        check_release_metadata(tmp_path, "v1.2.4")


def test_release_metadata_requires_dated_changelog_entry(tmp_path: Path) -> None:
    _write_release_metadata(tmp_path)
    (tmp_path / "WHATS_NEW.md").write_text(
        "## Unreleased\n\n_No unreleased changes._\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"no dated 1\.2\.3 release section"):
        check_release_metadata(tmp_path, "v1.2.3")


def test_release_metadata_requires_empty_unreleased_section(tmp_path: Path) -> None:
    _write_release_metadata(tmp_path)
    (tmp_path / "WHATS_NEW.md").write_text(
        "## Unreleased\n\n- unfinished change\n\n## 1.2.3 - 2026-09-02\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Unreleased section must be empty"):
        check_release_metadata(tmp_path, "v1.2.3")


def test_sha256_manifest_is_sorted_and_uses_basename(tmp_path: Path) -> None:
    second = tmp_path / "b.whl"
    first = tmp_path / "a.tar.gz"
    second.write_bytes(b"second")
    first.write_bytes(b"first")
    destination = tmp_path / "SHA256SUMS.txt"

    write_sha256_manifest([second, first], destination)

    expected = [
        f"{hashlib.sha256(b'first').hexdigest()}  a.tar.gz",
        f"{hashlib.sha256(b'second').hexdigest()}  b.whl",
    ]
    assert destination.read_text(encoding="utf-8").splitlines() == expected


def test_release_builds_and_publishes_only_after_ci_passes_on_the_tag() -> None:
    import yaml

    workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))
    release = yaml.safe_load((workflows / "release.yml").read_text(encoding="utf-8"))

    # PyYAML reads the bare key ``on`` as True.
    assert "workflow_call" in ci[True]
    jobs = release["jobs"]
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yml"
    for name, job in jobs.items():
        if name == "ci":
            continue
        needs = job.get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        # Every job depends on CI directly or through a job that does.
        assert needs, f"release job {name} runs without waiting for CI"
    assert jobs["python-distributions"]["needs"] == "ci"
    assert jobs["windows-installer"]["needs"] == "ci"


def test_ci_runs_once_per_change_and_release_assets_are_never_replaced() -> None:
    import yaml

    workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))
    assert ci[True]["push"] == {"branches": ["main"]}
    assert "pull_request" in ci[True]
    release = (workflows / "release.yml").read_text(encoding="utf-8")
    upload = next(line for line in release.splitlines() if "gh release upload" in line)
    assert "--clobber" not in upload


def test_the_nwb_stack_is_pinned_within_the_declared_ranges_and_used_everywhere() -> None:
    import tomllib

    from packaging.requirements import Requirement

    root = Path(__file__).resolve().parents[1]
    pins = {}
    for line in (root / "constraints" / "nwb-stack.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, version = line.split("==")
            pins[name.strip()] = version.strip()
    assert set(pins) == {
        "pynwb",
        "hdmf",
        "ndx-fiber-photometry",
        "ndx-ophys-devices",
        "nwbinspector",
    }
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    declared = {Requirement(r).name: Requirement(r) for r in project["project"]["dependencies"]}
    for name, version in pins.items():
        assert name in declared, f"{name} is pinned but not declared"
        assert declared[name].specifier.contains(version), f"{name}=={version} out of range"
    for workflow in ("ci.yml", "release.yml"):
        text = (root / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert "PIP_CONSTRAINT: ${{ github.workspace }}/constraints/nwb-stack.txt" in text


def test_every_workflow_action_is_pinned_to_a_commit() -> None:
    import re

    root = Path(__file__).resolve().parents[1]
    for workflow in (root / ".github" / "workflows").glob("*.yml"):
        for line in workflow.read_text(encoding="utf-8").splitlines():
            match = re.search(r"uses:\s*([^\s#]+)", line)
            if match is None or match[1].startswith("./"):
                continue
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", match[1]), (
                f"{workflow.name}: {match[1]} is not pinned to a commit SHA"
            )
    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "continue-on-error" not in release


def test_the_source_release_leaves_out_the_legacy_archive(tmp_path: Path) -> None:
    import subprocess
    import sys
    import tarfile

    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "sdist", "-d", str(tmp_path)],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (sdist,) = tmp_path.glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        names = archive.getnames()

    assert any(name.endswith("src/driftless_photometry/__init__.py") for name in names)
    assert any(name.endswith("/tests/conftest.py") for name in names)
    assert not any("old mescoscope" in name for name in names)
    assert not any(name.endswith((".hex", ".mlapp", ".pcapng")) for name in names)


def test_wheel_smoke_shows_a_failed_commands_output(tmp_path: Path, capsys) -> None:
    import os
    import subprocess
    import sys

    import pytest

    from tools.wheel_smoke import _run

    with pytest.raises(subprocess.CalledProcessError):
        _run(
            [sys.executable, "-c", "import sys; print('why it failed'); sys.exit(3)"],
            cwd=tmp_path,
            environment=dict(os.environ),
        )
    assert "why it failed" in capsys.readouterr().out


def test_the_windows_build_never_compresses_with_upx() -> None:
    spec = Path(__file__).resolve().parents[1] / "packaging/windows/DriftlessBundlePhotometry.spec"
    assert "upx=True" not in spec.read_text(encoding="utf-8")


def test_the_installer_asks_before_installing_an_older_version() -> None:
    script = (
        Path(__file__).resolve().parents[1] / "packaging/windows/DriftlessBundlePhotometry.iss"
    ).read_text(encoding="utf-8")
    app_id = script.split("AppId={{", 1)[1].split("}", 1)[0]

    assert "function InitializeSetup(): Boolean;" in script
    # The guard reads the version this same AppId registered when it was installed.
    assert f"Uninstall\\{{{app_id}}}_is1" in script
    assert "CompareVersions('{#AppVersion}', Installed) < 0" in script
    assert "MB_YESNO, IDNO) = IDYES" in script  # silent installs answer No


def test_type_check_ratchet_lists_only_real_modules() -> None:
    import tomllib

    config = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["tool"]["mypy"]
    (override,) = config["overrides"]
    modules = override["module"]
    assert override["ignore_errors"] is True
    assert modules == sorted(modules)
    for module in modules:
        path = Path("src", *module.split("."))
        assert path.with_suffix(".py").exists(), f"{module} no longer exists; drop it"
