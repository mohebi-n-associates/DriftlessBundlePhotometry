"""The fiber array panel stands alone: ROI tabs, choices and locks without the window."""

from __future__ import annotations

from PySide6.QtCore import QObject

from driftless_photometry.config import ROIChoicesConfig
from driftless_photometry.gui.fiber_panel import FiberArrayPanel, changed_choices


class _Recorder(QObject):
    """Signal listeners as methods: lambda connections were dropped on macOS CI."""

    def __init__(self, panel: FiberArrayPanel) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        panel.count_changed.connect(self.count)
        panel.roi_enabled_changed.connect(self.enabled)
        panel.metadata_edited.connect(self.metadata)
        panel.labels_edited.connect(self.labels)
        panel.choices_changed.connect(self.choices)
        panel.apply_diameter_requested.connect(self.apply)
        panel.diameter_entered.connect(self.diameter)

    def count(self, value: int) -> None:
        self.calls.append(("count", value))

    def enabled(self, index: int, checked: bool) -> None:
        self.calls.append(("enabled", (index, checked)))

    def metadata(self) -> None:
        self.calls.append(("metadata", None))

    def labels(self) -> None:
        self.calls.append(("labels", None))

    def choices(self, change: ROIChoicesConfig, added: bool) -> None:
        self.calls.append(("choices", (change, added)))

    def apply(self, index: int) -> None:
        self.calls.append(("apply", index))

    def diameter(self, index: int, camera: int, value: float) -> None:
        self.calls.append(("diameter", (index, camera, value)))


def _panel(qtbot, count: int = 2) -> FiberArrayPanel:
    panel = FiberArrayPanel(count, ROIChoicesConfig(animal_ids=("mouse-A",)))
    qtbot.addWidget(panel)
    panel.rebuild(count)
    return panel


def test_rebuilding_keeps_what_remaining_rois_had(qtbot) -> None:
    panel = _panel(qtbot, 2)
    panel.editors[1].label_edit.setText("NAc left")
    panel.editors[1].enabled_check.setChecked(False)

    panel.rebuild(3)

    assert [panel.label(i) for i in range(3)] == ["Fiber 1", "NAc left", "Fiber 3"]
    assert panel.label(7) == ""
    assert panel.tabs.tabText(1) == "ROI 2 (off)"
    assert panel.enabled_count() == 2
    assert panel.editors[2].animal_id_edit.choices() == ("mouse-A",)


def test_edits_are_reported_with_their_roi(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)

    panel.editors[1].enabled_check.setChecked(False)
    panel.editors[0].label_edit.setText("DMS")
    panel.editors[1].apply_diameter_button.click()
    panel.editors[0].diameter_spins[2].setValue(80.0)

    assert recorder.calls == [
        ("enabled", (1, False)),
        ("metadata", None),
        ("labels", None),
        ("apply", 1),
        ("diameter", (0, 2, 80.0)),
    ]
    assert panel.tabs.tabText(1) == "ROI 2 (off)"


def test_a_loaded_count_is_not_an_edit_but_a_typed_one_is(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)

    panel.set_count(5)
    assert panel.count() == 5 and recorder.calls == []
    panel.fiber_count_spin.setValue(6)
    assert recorder.calls == [("count", 6)]


def test_a_new_choice_reaches_every_roi(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)

    panel.editors[0].animal_id_edit.added.emit("mouse-B")

    assert panel.choices.animal_ids == ("mouse-A", "mouse-B")
    assert all(e.animal_id_edit.choices() == ("mouse-A", "mouse-B") for e in panel.editors)
    assert recorder.calls == [("choices", (ROIChoicesConfig(animal_ids=("mouse-B",)), True))]

    panel.editors[1].animal_id_edit.removed.emit("mouse-A")
    assert panel.choices.animal_ids == ("mouse-B",)


def test_changed_choices_adds_and_removes_per_field() -> None:
    choices = ROIChoicesConfig(animal_ids=("a",), brain_regions=("DMS",))

    added = changed_choices(choices, ROIChoicesConfig(brain_regions=("NAc",)), added=True)
    removed = changed_choices(added, ROIChoicesConfig(brain_regions=("DMS",)), added=False)

    assert added.brain_regions == ("DMS", "NAc") and added.animal_ids == ("a",)
    assert removed.brain_regions == ("NAc",)


def test_locking_freezes_the_count_and_diameters(qtbot) -> None:
    panel = _panel(qtbot)

    panel.set_geometry_locked(True)
    assert not panel.fiber_count_spin.isEnabled()
    assert not panel.editors[0].diameter_spins[1].isEnabled()
    assert not panel.editors[1].apply_diameter_button.isEnabled()
    panel.set_geometry_locked(False)
    assert panel.editors[1].diameter_spins[2].isEnabled()


def test_diameters_are_shown_without_reporting_edits(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)

    panel.show_diameters((40.0, 544.0), {1: [60.0, 70.0], 2: [90.0]}, two_cameras=True)

    assert recorder.calls == []
    assert panel.editors[1].diameter_spins[1].value() == 70.0
    assert panel.editors[0].diameter_spins[2].value() == 90.0
    assert panel.editors[0].diameter_spins[1].minimum() == 40.0
    assert not panel.editors[0].diameter_spins[2].isHidden()
    panel.show_diameters((4.0, 480.0), {1: [60.0, 70.0]}, two_cameras=False)
    assert panel.editors[0].diameter_spins[2].isHidden()
