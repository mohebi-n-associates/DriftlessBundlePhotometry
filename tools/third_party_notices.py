"""Write the third-party notices bundled with the frozen desktop application.

The Windows build bundles Python, Qt (through PySide6), HDF5 (through h5py), NumPy, the
NWB stack and, for RWD rigs, Allied Vision's VmbC (through vmbpy). Their licences ask
for their notices to travel with the binaries. This collects them from the build
environment itself, so the file always matches what was bundled:

- every distribution DBF's runtime needs (its dependencies and the ``gui``, ``rwd`` and
  ``power-meter`` extras, followed transitively), with its version, declared licence,
  home page and the licence files its wheel ships;
- Python's own licence;
- for a distribution whose wheel ships no licence text, a text kept in
  ``packaging/licenses/<distribution>.txt`` if there is one; otherwise the notice
  names the licence and where to find its text, and the distribution is listed as
  missing its text, so a release can see and fix it.

Usage: ``python tools/third_party_notices.py OUTPUT``.
"""

from __future__ import annotations

import importlib.metadata as metadata
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from packaging.requirements import Requirement

ROOT_DISTRIBUTION = "driftless-bundle-photometry"
RUNTIME_EXTRAS = ("gui", "rwd", "power-meter")
LICENSE_DIRECTORY = Path(__file__).resolve().parents[1] / "packaging" / "licenses"
_LICENSE_FILE = re.compile(r"(LICEN[CS]E|COPYING|NOTICE)", re.IGNORECASE)

SPECIAL_NOTES = {
    "pyside6": (
        "Qt and Qt for Python are used under the GNU Lesser General Public License v3. "
        "DBF loads the Qt libraries dynamically from this folder; you may replace them "
        "with your own build of the same version. Their source code is available from "
        "https://download.qt.io/official_releases/QtForPython/ and "
        "https://code.qt.io."
    ),
    "vmbpy": (
        "vmbpy bundles Allied Vision's VmbC runtime and GenICam libraries, distributed "
        "under Allied Vision's licence terms, which ship with the package below."
    ),
}


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_distributions(
    root: str = ROOT_DISTRIBUTION, extras: Iterable[str] = RUNTIME_EXTRAS
) -> list[metadata.Distribution]:
    """The installed distributions DBF's runtime needs, transitively, without DBF."""

    seen: dict[str, metadata.Distribution] = {}
    pending: list[tuple[str, tuple[str, ...]]] = [(root, tuple(extras))]
    while pending:
        name, wanted = pending.pop()
        try:
            distribution = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # an optional extra not installed in this build
        key = canonical(distribution.metadata["Name"])
        if key in seen and not wanted:
            continue
        seen[key] = distribution
        for text in distribution.requires or ():
            requirement = Requirement(text)
            environments = [{"extra": extra} for extra in wanted] or [{"extra": ""}]
            if requirement.marker is not None and not any(
                requirement.marker.evaluate(environment) for environment in environments
            ):
                continue
            child = canonical(requirement.name)
            if child not in seen or requirement.extras:
                pending.append((child, tuple(requirement.extras)))
    seen.pop(canonical(root), None)
    return sorted(seen.values(), key=lambda d: canonical(d.metadata["Name"]))


def licence_texts(distribution: metadata.Distribution) -> list[tuple[str, str]]:
    texts = []
    for file in distribution.files or ():
        if not _LICENSE_FILE.search(Path(str(file)).name):
            continue
        path = Path(str(distribution.locate_file(file)))
        try:
            texts.append((str(file), path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return texts


def notice(distribution: metadata.Distribution) -> tuple[str, bool]:
    """One distribution's notice, and whether it includes licence text."""

    meta = distribution.metadata
    name = meta["Name"]
    licence = meta.get("License-Expression") or (meta.get("License") or "").strip()
    licence = licence.splitlines()[0] if licence else "not declared"
    home = meta.get("Home-page") or next(
        (url.split(",", 1)[1].strip() for url in meta.get_all("Project-URL") or ()), ""
    )
    lines = [f"{name} {distribution.version}", f"Licence: {licence}"]
    if home:
        lines.append(f"Home: {home}")
    note = SPECIAL_NOTES.get(canonical(name))
    if note:
        lines += ["", note]
    texts = licence_texts(distribution)
    kept = LICENSE_DIRECTORY / f"{canonical(name)}.txt"
    if not texts and kept.exists():
        texts = [(kept.name, kept.read_text(encoding="utf-8"))]
    for file, text in texts:
        lines += ["", f"--- {file} ---", text.rstrip()]
    if not texts:
        lines += [
            "",
            f"This package ships no licence text. Its licence is {licence}; see its home "
            "page for the full text.",
        ]
    return "\n".join(lines), bool(texts)


def python_notice() -> tuple[str, bool]:
    candidates = [
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE",
        Path(sys.base_prefix)
        / "lib"
        / f"python{sys.version_info[0]}.{sys.version_info[1]}"
        / "LICENSE.txt",
    ]
    header = f"Python {sys.version.split()[0]}\nLicence: PSF-2.0\nHome: https://www.python.org"
    for path in candidates:
        if path.exists():
            return (
                f"{header}\n\n{path.read_text(encoding='utf-8', errors='replace').rstrip()}",
                True,
            )
    return f"{header}\n\nSee https://docs.python.org/3/license.html for the full text.", False


def write_notices(output: Path) -> list[str]:
    """Write the notices; return the names whose licence text could not be included."""

    sections, missing = [], []
    text, found = python_notice()
    sections.append(text)
    if not found:
        missing.append("Python")
    for distribution in runtime_distributions():
        text, found = notice(distribution)
        sections.append(text)
        if not found:
            missing.append(distribution.metadata["Name"])
    rule = "\n\n" + "=" * 79 + "\n\n"
    header = (
        "Driftless Bundle Photometry bundles the third-party software below. Each is "
        "distributed under its own licence, reproduced or referenced here.\n"
    )
    if missing:
        header += (
            "\nLicence text not included for: " + ", ".join(missing) + ". See each "
            "section for where to find it.\n"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(header + rule + rule.join(sections) + "\n", encoding="utf-8")
    return missing


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    missing = write_notices(Path(argv[0]))
    if missing:
        print("Licence text not bundled for: " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
