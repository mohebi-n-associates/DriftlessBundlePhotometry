"""The TTL inputs and events panel: inputs to record, operator markers, named pulses.

The panel owns its widgets and turns them into, and from, the session's TTL input,
event-marker and TTL-event settings. Which ROIs exist is the window's: the panel asks
through ``rois`` (held weakly, so the panel never keeps the window alive) and says
through ``markers_changed`` when the window's marker buttons must be rebuilt.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Sequence
from types import MethodType
from typing import Literal, cast

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QToolButton,
    QWidget,
)

from driftless_photometry.config import (
    EVENT_MARKER_KEYS,
    EdgeSelection,
    EventMarkerConfig,
    ROIConfig,
    SessionConfig,
    TTLEventRuleConfig,
    TTLInputConfig,
)

from .slots import button_slot, slot

MarkerKey = Literal["1", "2", "3", "4", "5", "6", "7", "8", "9"]
TTL_LINES = (1, 2, 3, 4)
MARKER_ROWS = 4
"""Marker rows shown in setup; settings files may define markers for keys up to 9."""
TTL_EVENT_ROWS = 4


def ttl_line_combo() -> QComboBox:
    combo = QComboBox()
    for line in TTL_LINES:
        combo.addItem(f"Input {line}", line)
    return combo


class EventSettingsPanel(QGroupBox):
    markers_changed = Signal()
    """The operator markers changed; the window rebuilds its marker buttons."""

    def __init__(
        self, rois: Callable[[], Sequence[ROIConfig]], parent: QWidget | None = None
    ) -> None:
        super().__init__("TTL inputs and events", parent)
        self._rois = weakref.WeakMethod(rois) if isinstance(rois, MethodType) else (lambda: rois)
        self._roi_selection: dict[int, tuple[str, ...]] = {}
        self._extra_markers: tuple[EventMarkerConfig, ...] = ()
        self._extra_ttl_events: tuple[TTLEventRuleConfig, ...] = ()
        layout = QGridLayout(self)
        layout.setColumnStretch(1, 1)
        row = 0

        def heading(text: str, hint: str) -> None:
            nonlocal row
            title = QLabel(text)
            title.setObjectName("eyebrow")
            title.setToolTip(hint)
            layout.addWidget(title, row, 0, 1, 4)
            row += 1

        heading("TTL INPUTS", "Inputs DBF records, with the label stored in the NWB files")
        self.ttl_input_rows: dict[int, tuple[QCheckBox, QLineEdit, QComboBox]] = {}
        self.ttl_roi_buttons: dict[int, QToolButton] = {}
        for line in TTL_LINES:
            check = QCheckBox(f"Input {line}")
            label = QLineEdit(f"behavior_{line}")
            label.setMaxLength(64)
            edges = QComboBox()
            for text, selection in (
                ("both edges", "both"),
                ("rising only", "rising"),
                ("falling only", "falling"),
            ):
                edges.addItem(text, selection)
            rois_button = QToolButton()
            rois_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            rois_button.setToolTip(
                "The ROIs (animals) this input belongs to; only their NWB files get its edges"
            )
            menu = QMenu(rois_button)
            menu.aboutToShow.connect(button_slot(menu, self._fill_roi_menu, line, menu))
            rois_button.setMenu(menu)
            layout.addWidget(check, row, 0)
            layout.addWidget(label, row, 1)
            layout.addWidget(rois_button, row, 2)
            layout.addWidget(edges, row, 3)
            self.ttl_input_rows[line] = (check, label, edges)
            self.ttl_roi_buttons[line] = rois_button
            row += 1

        heading(
            "MARKERS",
            "Press the number key or the marker's button while recording; blank names are off",
        )
        self.marker_name_edits: dict[str, QLineEdit] = {}
        for key in EVENT_MARKER_KEYS[:MARKER_ROWS]:
            name = QLineEdit()
            name.setMaxLength(64)
            name.setPlaceholderText("type a name to use this key")
            layout.addWidget(QLabel(f"Key {key}"), row, 0)
            layout.addWidget(name, row, 1, 1, 3)
            name.textChanged.connect(self._on_marker_edited)
            self.marker_name_edits[key] = name
            row += 1

        heading(
            "NAMED TTL EVENTS",
            "Name pulses on an input by their width, from rising to falling edge; the "
            "input must record both edges",
        )
        self.ttl_event_rows: list[
            tuple[QCheckBox, QComboBox, QDoubleSpinBox, QDoubleSpinBox, QLineEdit]
        ] = []
        for index in range(TTL_EVENT_ROWS):
            check = QCheckBox()
            line_combo = ttl_line_combo()
            low = QDoubleSpinBox()
            high = QDoubleSpinBox()
            for spin, value in ((low, 0.0), (high, 100.0)):
                spin.setRange(0.0, 3_600_000.0)
                spin.setDecimals(0)
                spin.setSuffix(" ms")
                spin.setValue(value)
            low.setToolTip("Shortest pulse width that gets this name")
            high.setToolTip("Pulses at least this wide do not get this name")
            name = QLineEdit(f"TTL event {index + 1}")
            name.setMaxLength(64)
            widths = QWidget()
            widths_layout = QHBoxLayout(widths)
            widths_layout.setContentsMargins(0, 0, 0, 0)
            widths_layout.addWidget(low)
            widths_layout.addWidget(QLabel("to"))
            widths_layout.addWidget(high)
            layout.addWidget(check, row, 0)
            layout.addWidget(name, row, 1)
            layout.addWidget(line_combo, row, 2)
            layout.addWidget(widths, row, 3)
            self.ttl_event_rows.append((check, line_combo, low, high, name))
            row += 1
        self.extra_label = QLabel()
        self.extra_label.setObjectName("hint")
        self.extra_label.setWordWrap(True)
        layout.addWidget(self.extra_label, row, 0, 1, 4)

    def _on_marker_edited(self, *_args: object) -> None:
        self.markers_changed.emit()

    def _current_rois(self) -> Sequence[ROIConfig]:
        rois = self._rois()
        return () if rois is None else rois()

    def _known_fiber_ids(self) -> tuple[str, ...]:
        return tuple(roi.fiber_id for roi in self._current_rois())

    # Settings.

    def ttl_inputs(self) -> tuple[TTLInputConfig, ...]:
        known = self._known_fiber_ids()
        return tuple(
            TTLInputConfig(
                line=line,
                label=label.text().strip() or f"input_{line}",
                edges=EdgeSelection(edges.currentData()),
                fiber_ids=tuple(
                    fiber for fiber in self._roi_selection.get(line, ()) if fiber in known
                ),
            )
            for line, (check, label, edges) in self.ttl_input_rows.items()
            if check.isChecked()
        )

    def markers(self) -> tuple[EventMarkerConfig, ...]:
        shown = tuple(
            EventMarkerConfig(key=cast(MarkerKey, key), name=edit.text().strip())
            for key, edit in self.marker_name_edits.items()
            if edit.text().strip()
        )
        return shown + self._extra_markers

    def ttl_events(self) -> tuple[TTLEventRuleConfig, ...]:
        return (
            tuple(
                TTLEventRuleConfig(
                    line=line.currentData(),
                    min_width_ms=low.value(),
                    max_width_ms=high.value(),
                    name=name.text().strip() or f"TTL event {index + 1}",
                )
                for index, (check, line, low, high, name) in enumerate(self.ttl_event_rows)
                if check.isChecked()
            )
            + self._extra_ttl_events
        )

    def load(self, config: SessionConfig) -> None:
        # Settings files may hold markers on keys 5-9 and more TTL rules than the panel
        # shows; keep them unchanged rather than dropping them.
        self._extra_markers = tuple(
            marker for marker in config.event_markers if marker.key not in self.marker_name_edits
        )
        self._extra_ttl_events = tuple(config.ttl_events[len(self.ttl_event_rows) :])
        kept = []
        if self._extra_markers:
            keys = ", ".join(marker.key for marker in self._extra_markers)
            kept.append(f"markers on keys {keys}")
        if self._extra_ttl_events:
            kept.append(f"{len(self._extra_ttl_events)} more named TTL event(s)")
        self.extra_label.setText(
            "Also kept from the settings file: " + " and ".join(kept) if kept else ""
        )
        self.extra_label.setVisible(bool(kept))
        inputs = {ttl.line: ttl for ttl in config.ttl_inputs}
        for line, (check, label, edges) in self.ttl_input_rows.items():
            ttl = inputs.get(line)
            check.setChecked(ttl is not None)
            self._roi_selection[line] = ttl.fiber_ids if ttl is not None else ()
            if ttl is not None:
                label.setText(ttl.label)
                edges.setCurrentIndex(edges.findData(ttl.edges.value))
        self.refresh_roi_buttons()
        markers: dict[str, str] = {marker.key: marker.name for marker in config.event_markers}
        for key, edit in self.marker_name_edits.items():
            edit.setText(markers.get(key, ""))
        for index, (check, line_combo, low, high, name) in enumerate(self.ttl_event_rows):
            rule = config.ttl_events[index] if index < len(config.ttl_events) else None
            check.setChecked(rule is not None)
            if rule is not None:
                line_combo.setCurrentIndex(line_combo.findData(rule.line))
                low.setValue(rule.min_width_ms)
                high.setValue(rule.max_width_ms)
                name.setText(rule.name)
        self.markers_changed.emit()

    # Which ROIs each input belongs to.

    def _fill_roi_menu(self, line: int, menu: QMenu) -> None:
        menu.clear()
        selected = set(self._roi_selection.get(line, ()))
        every = menu.addAction("All ROIs")
        every.setCheckable(True)
        every.setChecked(not selected)
        every.triggered.connect(button_slot(every, self.set_input_rois, line, ()))
        menu.addSeparator()
        for index, roi in enumerate(self._current_rois()):
            action = menu.addAction(f"ROI {index + 1} - {roi.label} ({roi.animal_id})")
            action.setCheckable(True)
            action.setChecked(roi.fiber_id in selected)
            action.triggered.connect(slot(action, self.toggle_input_roi, line, roi.fiber_id))

    def toggle_input_roi(self, line: int, fiber_id: str, checked: bool) -> None:
        selected = [f for f in self._roi_selection.get(line, ()) if f != fiber_id]
        if checked:
            selected.append(fiber_id)
        self.set_input_rois(line, tuple(selected))

    def set_input_rois(self, line: int, fiber_ids: tuple[str, ...]) -> None:
        self._roi_selection[line] = fiber_ids
        self.refresh_roi_buttons()

    def refresh_roi_buttons(self) -> None:
        known = self._known_fiber_ids()
        for line, button in self.ttl_roi_buttons.items():
            selected = [f for f in self._roi_selection.get(line, ()) if f in known]
            if not selected:
                button.setText("All ROIs")
            else:
                button.setText(", ".join(f"ROI {known.index(f) + 1}" for f in selected))
