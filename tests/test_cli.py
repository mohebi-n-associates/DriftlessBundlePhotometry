import json
from pathlib import Path

import pytest
from pynwb import NWBHDF5IO

from driftless_photometry.cli import LEGACY_RWD_SPOOL_NOTICE, build_parser, main
from driftless_photometry.settings import configuration_from_nwb
from tools.release import project_version

ROOT = Path(__file__).resolve().parents[1]


def test_cli_reports_short_name_and_version(capsys) -> None:
    with pytest.raises(SystemExit, match="0"):
        build_parser().parse_args(["--version"])

    assert capsys.readouterr().out == f"DBF {project_version(ROOT)}\n"


def test_headless_cli_writes_machine_readable_result(tmp_path: Path, capsys) -> None:
    exit_code = main(
        [
            "--headless",
            "--duration",
            "0.04",
            "--fibers",
            "2",
            "--output",
            str(tmp_path),
        ]
    )

    result = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert result["frames"] == 1
    assert result["trace_samples"] == 1
    assert result["stopped_by_request"] is False
    assert result["roi_files"] == 2
    assert len(result["nwb_paths"]) == 2
    for nwb_path_text in result["nwb_paths"]:
        nwb_path = Path(nwb_path_text)
        assert nwb_path.is_file()
        with NWBHDF5IO(nwb_path, mode="r", load_namespaces=True) as io:
            nwbfile = io.read()
            assert len(nwbfile.events["camera_frames"]) == 1
            assert len(nwbfile.processing["photometry"]["camera_rois"]) == 1
            assert "camera_frames" not in nwbfile.acquisition
        restored, warnings = configuration_from_nwb(nwb_path)
        assert restored.recording_duration_s == 0.04
        assert warnings == []


def test_cli_inspects_only_recovery_spools_without_mutating_directory(
    tmp_path: Path,
    capsys,
) -> None:
    ordinary = tmp_path / "ordinary-directory"
    ordinary.mkdir()

    exit_code = main(["--inspect-spools", str(tmp_path)])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == []
    assert ordinary.is_dir()


def test_cli_reports_and_refuses_legacy_rwd_tcp_spools(tmp_path: Path, capsys) -> None:
    legacy = tmp_path / "rwd-20260901T120000-000000Z.rwd-spool"
    legacy.mkdir()

    assert main(["--inspect-spools", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"path": str(legacy), "unsupported": LEGACY_RWD_SPOOL_NOTICE}
    ]

    with pytest.raises(SystemExit):
        main(["--recover-spool", str(legacy)])
    assert "recover them with DBF 0.2.1" in capsys.readouterr().err
    assert legacy.is_dir()


@pytest.mark.parametrize(
    "removed_flag",
    ["--rwd-settings", "--rwd-wire-capture", "--rwd-replay", "--inspect-rwd-capture"],
)
def test_cli_no_longer_offers_rwd_tcp_modes(removed_flag: str, tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([removed_flag, str(tmp_path / "unused")])


def test_cli_checks_devices_without_leds_and_reports_json(monkeypatch, tmp_path, capsys):
    import json

    from driftless_photometry.hardware import rwd_devices
    from driftless_photometry.hardware.rwd_devices import DeviceStatus, RWDDeviceReport

    seen = {}

    def fake_check(config):
        seen["port"] = config.source.controller_port
        return RWDDeviceReport(
            DeviceStatus("Controller", True, "R821 on COM7"),
            (
                DeviceStatus("Camera 1 (410/470 nm)", True, "1800 U-040m"),
                DeviceStatus("Camera 2 (560 nm)", False, "no camera with DeviceUserID 2"),
            ),
        )

    monkeypatch.setattr(rwd_devices, "check_rwd_devices", fake_check)
    report = tmp_path / "check.json"
    assert main(["--check-devices", "--port", "COM7", "--report", str(report)]) == 1
    assert seen["port"] == "COM7"
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["ok"] is False
    assert [d["ok"] for d in written["devices"]] == [True, True, False]
    assert json.loads(capsys.readouterr().out) == written


def test_cli_device_options_need_check_devices():
    with pytest.raises(SystemExit):
        main(["--report", "x.json"])


@pytest.mark.parametrize(
    ("argv", "demo"),
    [([], False), (["--gui"], False), (["--demo"], True), (["--fibers", "2"], False)],
)
def test_cli_opens_the_gui_unless_a_headless_mode_is_chosen(monkeypatch, argv, demo) -> None:
    import driftless_photometry.gui.app as app

    calls = []
    monkeypatch.setattr(app, "run_gui", lambda **kwargs: calls.append(kwargs) or 0)

    assert main(argv) == 0
    assert len(calls) == 1 and calls[0]["demo"] is demo
    assert calls[0]["default_fibers"] == (2 if "--fibers" in argv else 3)


def test_cli_realtime_needs_headless(monkeypatch) -> None:
    import driftless_photometry.gui.app as app

    monkeypatch.setattr(app, "run_gui", lambda **kwargs: pytest.fail("GUI opened"))
    with pytest.raises(SystemExit, match="2"):
        main(["--realtime"])


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--headless", "--duration", "-1"], "--duration must be a positive"),
        (["--headless", "--duration", "nan"], "--duration must be a positive"),
        (["--inspect-spools", "no/such/folder"], "--inspect-spools needs an existing folder"),
        (["--recover-spool", "no/such.photometry-spool"], "--recover-spool needs an existing"),
    ],
)
def test_cli_reports_bad_input_as_a_usage_error_not_a_traceback(
    argv, message, capsys, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="2"):
        main(argv)
    assert message in capsys.readouterr().err


def test_bench_record_overrides_are_validated(tmp_path: Path) -> None:
    from driftless_photometry.config import demo_config
    from driftless_photometry.settings import export_settings

    settings = tmp_path / "rig.json"
    export_settings(settings, demo_config(tmp_path, system="rwd"))

    # 200 000 s is beyond the 24 h limit; the snapshot could not be re-imported before.
    with pytest.raises(SystemExit, match="settings are not valid"):
        main(["--bench-record", str(settings), "--duration", "200000"])


def test_inspect_spools_lists_a_damaged_spool_without_hiding_the_others(
    tmp_path: Path, capsys
) -> None:
    import json

    from test_recovery import _submit_frames

    from driftless_photometry.config import demo_config
    from driftless_photometry.storage import SessionSpool

    spools = []
    for name in ("good", "bad"):
        config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
        spool = SessionSpool(config.model_copy(update={"session_id": f"{name}-spool"}))
        _submit_frames(spool, 4)
        spool.close(complete=False)
        spools.append(spool.path)
    (spools[1] / "manifest.json").write_text("{broken", encoding="utf-8")

    assert main(["--inspect-spools", str(tmp_path)]) == 0

    listed = json.loads(capsys.readouterr().out)
    errors = [item for item in listed if "error" in item]
    assert [item["path"] for item in errors] == [str(spools[1])]
    assert [item["path"] for item in listed if "frames" in item] == [str(spools[0])]
