"""The frozen app's third-party notices come from the environment it bundles."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools import third_party_notices as notices


def _names() -> set[str]:
    return {notices.canonical(d.metadata["Name"]) for d in notices.runtime_distributions()}


def test_runtime_set_follows_dependencies_and_extras_but_not_dev_tools() -> None:
    names = _names()

    assert {"numpy", "h5py", "pynwb", "hdmf", "pydantic"} <= names  # core, transitively
    assert {"pyside6", "pyqtgraph"} <= names  # the gui extra
    assert "pytest" not in names and "ruff" not in names  # dev tools are not bundled
    assert notices.ROOT_DISTRIBUTION not in names


def test_notices_carry_licence_texts_and_say_what_is_missing(tmp_path: Path) -> None:
    output = tmp_path / "THIRD_PARTY_NOTICES.txt"

    missing = notices.write_notices(output)

    text = output.read_text(encoding="utf-8")
    assert text.startswith("Driftless Bundle Photometry bundles the third-party software")
    assert "\nnumpy " in text and "Licence: BSD-3-Clause" in text
    assert "--- numpy-" in text  # numpy's own licence file, reproduced
    assert "\nPython " in text
    # Qt is LGPL: whatever its wheel ships, the notice says where its source is and that
    # it may be replaced. (Its macOS wheels ship no licence text; its Windows ones do.)
    assert "GNU Lesser General Public License v3" in text
    assert "https://download.qt.io/official_releases/QtForPython/" in text
    # Every package without licence text is named in the header, so a release sees it.
    if missing:
        assert "Licence text not included for: " + ", ".join(missing) in text
    for name in missing:
        assert "This package ships no licence text." in text and f"\n{name} " in text


def test_a_kept_licence_text_fills_a_missing_one(tmp_path: Path, monkeypatch) -> None:
    kept = tmp_path / "licenses"
    kept.mkdir()
    (kept / "pyserial.txt").write_text("BSD 3-Clause text for pyserial\n", encoding="utf-8")
    monkeypatch.setattr(notices, "LICENSE_DIRECTORY", kept)

    missing = notices.write_notices(tmp_path / "notices.txt")

    if "pyserial" not in _names():
        pytest.skip("pyserial is not installed in this environment")
    assert "pyserial" not in missing
    assert "BSD 3-Clause text for pyserial" in (tmp_path / "notices.txt").read_text("utf-8")
