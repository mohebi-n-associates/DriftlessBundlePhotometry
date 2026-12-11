from pathlib import Path


def test_agent_contracts_are_identical() -> None:
    root = Path(__file__).parents[1]
    assert (root / "AGENTS.md").read_bytes() == (root / "CLAUDE.md").read_bytes()


def test_pure_modules_named_in_the_contract_import_no_device_library() -> None:
    import subprocess
    import sys

    # A fresh interpreter, so modules other tests imported cannot hide an import.
    pure = (
        "driftless_photometry.hardware.rwd_controller_protocol",
        "driftless_photometry.hardware.rwd_usb_capture",
        "driftless_photometry.hardware.rwd_timing",
        "driftless_photometry.hardware.rwd_outputs",
        "driftless_photometry.hardware.controller_protocol",
        "driftless_photometry.timing",
        "driftless_photometry.roi",
        "driftless_photometry.acquisition",
    )
    code = (
        "import sys\n"
        + "".join(f"import {name}\n" for name in pure)
        + "device = ('serial', 'vmbpy', 'pyvisa', 'thorlabs_tsi_sdk', 'PySide6', 'pyqtgraph')\n"
        + "print(sorted(name for name in device if name in sys.modules))\n"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == "[]"
