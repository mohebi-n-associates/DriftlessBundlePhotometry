"""PyInstaller recipe for the self-contained Windows desktop application."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata

ROOT = Path.cwd()
ICON = ROOT / "build" / "windows" / "driftless-photometry.ico"

datas = collect_data_files("driftless_photometry")
hiddenimports = []
binaries = []

# PyNWB and its extensions discover schemas and classes dynamically. Collect their
# package data and submodules explicitly so the frozen application can write, reopen,
# and validate NWB files without a separate Python installation.
for package_name in (
    "hdmf",
    "pynwb",
    "ndx_fiber_photometry",
    "ndx_ophys_devices",
    "nwbinspector",
    # RWD hardware: the Allied Vision camera API ships VmbC and its GenICam DLLs inside
    # the wheel; the USB transport layer comes from the Vimba X installation on the PC.
    "vmbpy",
    # Thorlabs power meters through a VISA runtime (NI-VISA or Thorlabs' TLPM driver).
    "pyvisa",
):
    package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

for distribution_name in (
    "driftless-bundle-photometry",
    "hdmf",
    "h5py",
    "ndx-fiber-photometry",
    "ndx-ophys-devices",
    "numpy",
    "nwbinspector",
    "platformdirs",
    "pydantic",
    "pynwb",
    "pyqtgraph",
    "pyserial",
    "pyvisa",
    "vmbpy",
):
    datas += copy_metadata(distribution_name)

analysis = Analysis(
    [str(ROOT / "src" / "driftless_photometry" / "desktop.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
python_archive = PYZ(analysis.pure)

executable = EXE(
    python_archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="DriftlessBundlePhotometry",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON),
)

application = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    # UPX can corrupt Qt and Vimba X DLLs and trips antivirus scanners; never compress.
    upx=False,
    upx_exclude=[],
    name="DriftlessBundlePhotometry",
)

# Third-party notices beside the executable, from the environment just bundled: Qt
# (LGPL), Python, HDF5, NumPy, the NWB stack and, for RWD rigs, Allied Vision's VmbC.
import sys  # noqa: E402

sys.path.insert(0, str(ROOT))
from tools.third_party_notices import write_notices  # noqa: E402

_missing = write_notices(Path(DISTPATH) / "DriftlessBundlePhotometry" / "THIRD_PARTY_NOTICES.txt")
if _missing:
    print("Licence text not bundled for: " + ", ".join(_missing))
