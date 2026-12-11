# Release guide

GitHub Releases are the release authority. Publishing a release whose tag is exactly
`v<project-version>` starts `.github/workflows/release.yml`. The workflow builds from
that immutable tag and publishes the verified wheel and source distribution to
PyPI. It also creates a self-contained 64-bit Windows application, compiles and
smoke-tests a per-user installer, and attaches the installer, Python distributions,
and `SHA256SUMS.txt` to the matching GitHub release.

## One-time repository setup

An owner of the GitHub repository and the relevant package indexes must complete
these steps once. No PyPI API token is stored in GitHub.

1. In GitHub, create an environment named `pypi` and require a trusted reviewer
   (Settings → Environments → `pypi` → Required reviewers). The workflow cannot check
   this; without it, publishing goes ahead with no approval step. Restrict the
   environment's deployment branches and tags to `v*` tags.
2. On PyPI, add a pending Trusted Publisher for:
   - PyPI project: `driftless-bundle-photometry`
   - GitHub owner: `mohebi-n-associates`
   - repository: `DriftlessBundlePhotometry`
   - workflow: `release.yml`
   - environment: `pypi`

The first approved publish can create the project from the pending publisher. The
workflow requests short-lived OpenID Connect credentials and generates PyPI
provenance attestations; it does not use a password or repository secret.

## Prepare and publish a release

1. Choose the version and update `pyproject.toml`, the README version badge, and any
   exact-version regression assertions. The NWB stack is pinned in
   `constraints/nwb-stack.txt`, which CI and the release workflow apply to every install
   (`PIP_CONSTRAINT`). Change those pins only deliberately, with the full suite passing.
2. Move completed changelog entries from `Unreleased` into a dated version section,
   then leave a new empty `Unreleased` section.
3. Run the local gates:

   ```bash
   conda env update --file environment.yml --prune
   conda activate dbf
   python -m ruff check .
   python -m ruff format --check .
   python -m pytest
   python -m build
   python -m twine check --strict dist/*
   python tools/release.py check v<project-version>
   ```

4. Commit the release preparation, create and push the matching annotated tag
   (`git tag -a v<version> -m "DBF <version>"`, then `git push origin v<version>`; some
   earlier tags were lightweight by mistake), then create a GitHub release from that tag.
   Publishing the GitHub release starts the protected workflow. Release notes come from
   the version's section in `WHATS_NEW.md`; `docs/releases/` holds notes only for 0.2.0
   and 0.2.1.
5. The workflow first runs the whole CI workflow (lint, tests on Windows and macOS
   with Python 3.11–3.13, wheel smoke tests) on the release tag. Nothing is built or
   published unless every job passes. A release whose CI fails publishes nothing; fix
   the problem and release a new version.
6. Approve the `pypi` deployment when requested. Do not approve it unless the Python
   distribution checks and Windows install/uninstall smoke test passed.
7. Confirm that the GitHub release contains one `.whl`, one `.tar.gz`, the versioned
   Windows Setup `.exe`, and `SHA256SUMS.txt`, and that PyPI shows the same version.

The workflow fails before publication when the tag, package version, README, or
dated changelog section disagree. Every action is pinned to a commit SHA (Dependabot
proposes updates), and assets are attached only after build-provenance attestation
succeeds, which requires the repository to be public. PyPI files are immutable; fix a failed or incorrect
release with a new version rather than trying to replace an uploaded file.

## Windows package details

The Windows application is built with the `gui`, `rwd`, and `power-meter` extras, so it
bundles the Allied Vision camera API (`vmbpy`, with VmbC), `pyserial`, and `pyvisa`; the
rig PC still needs Vimba X (camera driver and USB transport layer) and, for power
meters, a VISA runtime. `--desktop-smoke` fails a frozen build that lacks any of these
libraries, and `--check-devices` checks a real rig without switching LEDs on.

To build it locally, mirror the workflow: `pip install -e ".[gui,rwd,power-meter,release]"`,
`python tools/make_windows_icon.py src/driftless_photometry/gui/assets/driftless-photometry.png build/windows/driftless-photometry.ico`,
then `python -m PyInstaller --noconfirm --clean packaging/windows/DriftlessBundlePhotometry.spec`.
Build into a short path (the repository's `dist\`): deeper folders push bundled DLL paths
past Windows' 260-character limit. With an Anaconda-based Python, put
`<anaconda>\Library\bin` on `PATH` for the build, or `_ctypes` is frozen without its
`ffi` DLL; the release workflow uses python.org Python and needs neither.

PyInstaller builds an onedir application so Qt, HDF5, PyNWB, NDX schemas, and their
native libraries remain explicit. Inno Setup packages that directory into one
downloadable installer. CI then performs a silent per-user install, launches the
installed executable, and uninstalls it before allowing publication.

The current installer is unsigned. Code signing, clean-machine physical-adapter
installation, and hardware validation remain release-readiness work and must be
completed before making corresponding hardware claims.
