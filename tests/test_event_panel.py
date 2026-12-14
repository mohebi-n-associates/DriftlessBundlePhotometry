"""The TTL inputs and events panel stands alone: settings in, settings out."""

from __future__ import annotations

import gc
from pathlib import Path

from PySide6.QtCore import QObject

from driftless_photometry.config import (
    EdgeSelection,
    EventMarkerConfig,
    TTLEventRuleConfig,
    TTLInputConfig,
    demo_config,
)
from driftless_photometry.gui.event_panel import EventSettingsPanel


class _Owner(QObject):
    """Stands in for the window: owns the ROIs and counts marker rebuilds."""

    def __init__(self, rois) -> None:
        super().__init__()
        self.rois = rois
        self.rebuilds = 0

    def current_rois(self):
        return self.rois

    def rebuild(self) -> None:
        self.rebuilds += 1


def _panel(qtbot, tmp_path: Path, fibers: int = 2):
    config = demo_config(tmp_path, fiber_count=fibers)
    owner = _Owner(config.rois)
    panel = EventSettingsPanel(owner.current_rois)
    qtbot.addWidget(panel)
    panel.markers_changed.connect(owner.rebuild)
    return panel, owner, config


def test_settings_round_trip_including_ones_the_panel_cannot_show(qtbot, tmp_path) -> None:
    panel, owner, config = _panel(qtbot, tmp_path)
    settings = config.model_copy(
        update={
            "ttl_inputs": (
                TTLInputConfig(line=2, label="lever", edges=EdgeSelection.RISING),
                TTLInputConfig(line=4, label="tone", fiber_ids=("fiber_02",)),
            ),
            "event_markers": (
                EventMarkerConfig(key="1", name="Tone"),
                EventMarkerConfig(key="7", name="Shock"),  # no row for key 7
            ),
            "ttl_events": tuple(
                TTLEventRuleConfig(line=4, min_width_ms=i, max_width_ms=i + 10, name=f"e{i}")
                for i in range(6)  # two more than the panel shows
            ),
        }
    )

    panel.load(settings)

    assert panel.ttl_inputs() == settings.ttl_inputs
    assert panel.markers() == settings.event_markers
    assert panel.ttl_events() == settings.ttl_events
    assert "keys 7" in panel.extra_label.text()
    assert "2 more named TTL event(s)" in panel.extra_label.text()
    assert panel.ttl_roi_buttons[4].text() == "ROI 2"
    assert owner.rebuilds >= 1  # loading markers asks the window to rebuild its buttons


def test_editing_a_marker_asks_for_a_rebuild(qtbot, tmp_path) -> None:
    panel, owner, _config = _panel(qtbot, tmp_path)
    before = owner.rebuilds

    panel.marker_name_edits["2"].setText("Reward")

    assert owner.rebuilds > before
    assert [marker.name for marker in panel.markers()] == ["Reward"]


def test_input_rois_follow_the_owners_rois(qtbot, tmp_path) -> None:
    panel, owner, config = _panel(qtbot, tmp_path, fibers=3)
    panel.ttl_input_rows[1][0].setChecked(True)

    panel.toggle_input_roi(1, "fiber_03", True)
    assert panel.ttl_roi_buttons[1].text() == "ROI 3"
    assert panel.ttl_inputs()[0].fiber_ids == ("fiber_03",)

    owner.rois = config.rois[:2]  # the operator removed ROI 3
    panel.refresh_roi_buttons()
    assert panel.ttl_roi_buttons[1].text() == "All ROIs"
    assert panel.ttl_inputs()[0].fiber_ids == ()

    panel.set_input_rois(1, ())
    assert panel.ttl_roi_buttons[1].text() == "All ROIs"


def test_the_panel_does_not_keep_its_owner_alive(qtbot, tmp_path) -> None:
    import weakref

    config = demo_config(tmp_path, fiber_count=1)
    owner = _Owner(config.rois)
    panel = EventSettingsPanel(owner.current_rois)
    qtbot.addWidget(panel)
    alive = weakref.ref(owner)

    del owner
    gc.collect()

    assert alive() is None
    assert panel.ttl_inputs() == ()  # with no owner there are no ROIs to assign
