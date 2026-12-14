"""The fiber array panel: ROI count, the circle lock, and each ROI's metadata tab.

Each ROI's tab holds its subject and implant metadata (label, animal, brain region,
sensor) and its circle diameter on each camera. The panel owns those widgets, the shared
dropdown choices, and the per-ROI tabs; it asks the window to act through signals. It
never touches the circles on the camera images: the window moves those and reports
their diameters and positions back through ``show_diameters`` and ``show_summary``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from driftless_photometry.config import ANIMAL_ID_PATTERN, ROIChoicesConfig, SessionConfig

from .choice_combo import ChoiceCombo
from .slots import button_slot, slot

MAX_FIBERS = 9


def starting_roi_choices(config: SessionConfig) -> ROIChoicesConfig:
    """The saved dropdown values, or, for settings saved before there were any, the
    values the ROIs use."""

    if config.roi_choices != ROIChoicesConfig():
        return config.roi_choices
    return ROIChoicesConfig().including(config.rois)


def changed_choices(
    choices: ROIChoicesConfig, change: ROIChoicesConfig, *, added: bool
) -> ROIChoicesConfig:
    """``choices`` with ``change``'s values added to, or removed from, each field."""

    return ROIChoicesConfig(
        **{
            field: tuple(
                value
                for value in (
                    *getattr(choices, field),
                    *(getattr(change, field) if added else ()),
                )
                if added or value not in getattr(change, field)
            )
            for field in ROIChoicesConfig.model_fields
        }
    )


class ROIMetadataEditor(QWidget):
    """Editable subject and implant metadata for one camera ROI."""

    def __init__(self, index: int) -> None:
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(6, 8, 6, 8)
        self.enabled_check = QCheckBox("Include in acquisition and NWB output")
        self.enabled_check.setChecked(True)
        self.label_edit = QLineEdit(f"Fiber {index + 1}")
        # Several fibers may share one animal, so its ID is picked, not unique per ROI.
        self.animal_id_edit = ChoiceCombo(
            f"animal-{index + 1:02d}", pattern=ANIMAL_ID_PATTERN, what="animal ID"
        )
        self.brain_region_edit = ChoiceCombo("not specified", what="brain region")
        self.sensor_type_edit = ChoiceCombo("not specified", what="sensor")
        self.choice_combos: dict[str, ChoiceCombo] = {
            "animal_ids": self.animal_id_edit,
            "brain_regions": self.brain_region_edit,
            "sensor_types": self.sensor_type_edit,
        }
        form.addRow("Enabled", self.enabled_check)
        form.addRow("ROI label", self.label_edit)
        form.addRow("Animal ID", self.animal_id_edit)
        form.addRow("Brain region", self.brain_region_edit)
        form.addRow("Sensor type", self.sensor_type_edit)
        self.diameter_spins: dict[int, QDoubleSpinBox] = {}
        for camera, label in ((1, "Diameter"), (2, "Diameter, camera 2")):
            spin = QDoubleSpinBox()
            spin.setDecimals(1)
            spin.setSuffix(" px")
            spin.setToolTip("Circle diameter; type a value or drag the circle's handle")
            form.addRow(label, spin)
            self.diameter_spins[camera] = spin
        self.apply_diameter_button = QPushButton("Apply diameter to all ROIs")
        self.apply_diameter_button.setToolTip(
            "Give every ROI this ROI's circle diameter on each camera; centres stay put"
        )
        form.addRow("", self.apply_diameter_button)
        self._form = form

    def set_camera2_visible(self, visible: bool) -> None:
        self._form.setRowVisible(self.diameter_spins[2], visible)
        label = self._form.labelForField(self.diameter_spins[1])
        if isinstance(label, QLabel):
            label.setText("Diameter, camera 1" if visible else "Diameter")

    def set_choices(self, choices: ROIChoicesConfig) -> None:
        for field, combo in self.choice_combos.items():
            combo.set_choices(getattr(choices, field))

    def values(self) -> dict[str, str | bool]:
        return {
            "enabled": self.enabled_check.isChecked(),
            "label": self.label_edit.text(),
            "animal_id": self.animal_id_edit.text(),
            "brain_region": self.brain_region_edit.text(),
            "sensor_type": self.sensor_type_edit.text(),
        }

    def restore(self, values: Mapping[str, str | bool]) -> None:
        self.enabled_check.setChecked(bool(values["enabled"]))
        self.label_edit.setText(str(values["label"]))
        self.animal_id_edit.setText(str(values["animal_id"]))
        self.brain_region_edit.setText(str(values["brain_region"]))
        self.sensor_type_edit.setText(str(values["sensor_type"]))


class FiberArrayPanel(QGroupBox):
    """How many fiber ROIs there are, whether their circles are locked, and who each is."""

    count_changed = Signal(int)
    """The operator changed the number of ROIs."""
    lock_toggled = Signal(bool)
    roi_enabled_changed = Signal(int, bool)
    """(ROI index, included): its tab already shows the change."""
    metadata_edited = Signal()
    """A label, animal, brain region or sensor changed."""
    labels_edited = Signal()
    """An ROI label changed; it follows ``metadata_edited``."""
    choices_changed = Signal(object, bool)
    """(the ``ROIChoicesConfig`` values, added): every ROI's dropdowns already show it."""
    apply_diameter_requested = Signal(int)
    """Give every ROI this ROI index's circle diameter."""
    diameter_entered = Signal(int, int, float)
    """(ROI index, camera, diameter in px) typed into a diameter box."""

    def __init__(self, fiber_count: int, choices: ROIChoicesConfig) -> None:
        super().__init__("Fiber array")
        self._choices = choices
        self.editors: list[ROIMetadataEditor] = []
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.fiber_count_spin = QSpinBox()
        self.fiber_count_spin.setRange(1, MAX_FIBERS)
        self.fiber_count_spin.setValue(fiber_count)
        self.fiber_count_spin.valueChanged.connect(self.count_changed)
        form.addRow("Circular ROIs", self.fiber_count_spin)
        self.roi_lock_check = QCheckBox("Lock ROI circles")
        self.roi_lock_check.setToolTip(
            "Stop circles from being moved or resized, and the number of ROIs from being "
            "changed, by accident; untick to edit them"
        )
        self.roi_lock_check.toggled.connect(self.lock_toggled)
        form.addRow("", self.roi_lock_check)
        layout.addLayout(form)
        self.instructions = QLabel(
            "Drag a circle to move its fiber ROI. Drag its handle to resize it. "
            "Each ROI has its own live trace row; wavelength colors remain consistent "
            "across every row."
        )
        self.instructions.setObjectName("hint")
        self.instructions.setWordWrap(True)
        layout.addWidget(self.instructions)
        metadata_title = QLabel("ONE NWB FILE PER ROI; FIBERS MAY SHARE AN ANIMAL")
        metadata_title.setObjectName("eyebrow")
        layout.addWidget(metadata_title)
        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(280)
        layout.addWidget(self.tabs)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        layout.addStretch(1)

    @property
    def choices(self) -> ROIChoicesConfig:
        return self._choices

    def count(self) -> int:
        return self.fiber_count_spin.value()

    def set_count(self, fiber_count: int) -> None:
        """Show a loaded ROI count without reporting it as an edit."""

        blocker = QSignalBlocker(self.fiber_count_spin)
        self.fiber_count_spin.setValue(fiber_count)
        del blocker

    def locked(self) -> bool:
        return self.roi_lock_check.isChecked()

    def enabled_count(self) -> int:
        return sum(editor.enabled_check.isChecked() for editor in self.editors)

    def is_enabled(self, index: int) -> bool:
        return self.editors[index].enabled_check.isChecked()

    def label(self, index: int) -> str:
        """An ROI's typed label, stripped; empty when there is no such ROI."""

        if index < len(self.editors):
            return self.editors[index].label_edit.text().strip()
        return ""

    def set_choices(self, choices: ROIChoicesConfig) -> None:
        self._choices = choices
        for editor in self.editors:
            editor.set_choices(choices)

    def rebuild(self, fiber_count: int) -> None:
        """One tab per ROI; ROIs that remain keep what the operator typed."""

        existing = [editor.values() for editor in self.editors]
        selected = min(self.tabs.currentIndex(), fiber_count - 1)
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            page.deleteLater()
        self.editors = []
        for index in range(fiber_count):
            editor = ROIMetadataEditor(index)
            editor.set_choices(self._choices)
            if index < len(existing):
                editor.restore(existing[index])
            self.editors.append(editor)
            editor.enabled_check.toggled.connect(
                slot(editor.enabled_check, self._on_enabled_changed, index)
            )
            for edit in (
                editor.label_edit,
                editor.animal_id_edit,
                editor.brain_region_edit,
                editor.sensor_type_edit,
            ):
                edit.textChanged.connect(self.metadata_edited)
            editor.label_edit.textChanged.connect(self.labels_edited)
            for field, combo in editor.choice_combos.items():
                combo.added.connect(slot(combo, self._on_choice_added, field))
                combo.removed.connect(slot(combo, self._on_choice_removed, field))
            editor.apply_diameter_button.clicked.connect(
                button_slot(editor.apply_diameter_button, self._on_apply_diameter, index)
            )
            for camera, spin in editor.diameter_spins.items():
                spin.valueChanged.connect(slot(spin, self._on_diameter_entered, index, camera))
            self.tabs.addTab(editor, _tab_title(index, editor.enabled_check.isChecked()))
        self.tabs.setCurrentIndex(max(0, selected))

    def restore(self, values: Sequence[Mapping[str, str | bool]]) -> None:
        for editor, saved in zip(self.editors, values, strict=True):
            editor.restore(saved)

    def set_geometry_locked(self, locked: bool) -> None:
        """Locked: the ROI count and every diameter control are read-only."""

        self.fiber_count_spin.setEnabled(not locked)
        for editor in self.editors:
            editor.apply_diameter_button.setEnabled(not locked)
            for spin in editor.diameter_spins.values():
                spin.setEnabled(not locked)

    def show_diameters(
        self,
        limits: tuple[float, float],
        diameters: Mapping[int, Sequence[float]],
        *,
        two_cameras: bool,
    ) -> None:
        """Show each circle's diameter per camera (display only, no feedback loop)."""

        low, high = limits
        for index, editor in enumerate(self.editors):
            editor.set_camera2_visible(two_cameras)
            for camera, spin in editor.diameter_spins.items():
                camera_diameters = diameters.get(camera, ())
                blocker = QSignalBlocker(spin)
                spin.setRange(low, high)
                if index < len(camera_diameters):
                    spin.setValue(camera_diameters[index])
                del blocker

    def show_summary(self, rows: Sequence[str]) -> None:
        self.summary.setText("<br>".join(rows))

    def _on_enabled_changed(self, index: int, checked: bool) -> None:
        if index < self.tabs.count():
            self.tabs.setTabText(index, _tab_title(index, checked))
        self.roi_enabled_changed.emit(index, checked)

    def _on_apply_diameter(self, index: int) -> None:
        self.apply_diameter_requested.emit(index)

    def _on_diameter_entered(self, index: int, camera: int, diameter: float) -> None:
        self.diameter_entered.emit(index, camera, diameter)

    def _on_choice_added(self, field: str, value: str) -> None:
        """Offer a newly typed dropdown value on every ROI."""

        self._change_choices(ROIChoicesConfig(**{field: (value,)}), added=True)

    def _on_choice_removed(self, field: str, value: str) -> None:
        """Take a value out of every ROI's dropdown."""

        self._change_choices(ROIChoicesConfig(**{field: (value,)}), added=False)

    def _change_choices(self, change: ROIChoicesConfig, *, added: bool) -> None:
        self.set_choices(changed_choices(self._choices, change, added=added))
        self.choices_changed.emit(change, added)


def _tab_title(index: int, enabled: bool) -> str:
    return f"ROI {index + 1}" + ("" if enabled else " (off)")
