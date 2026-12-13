"""The live trace store is Qt-free: its history, thinning and dF/F run headless."""

from __future__ import annotations

import numpy as np
import pytest

from driftless_photometry.gui.trace_model import TraceStore, TraceView


def _store(*, limit: int = 1_000, wavelengths=(470,), rows: int = 1) -> TraceStore:
    store = TraceStore(history_limit=limit)
    store.reset(wavelengths, rows)
    return store


def test_reset_makes_one_empty_trace_per_wavelength_and_row() -> None:
    store = _store(wavelengths=(405, 470), rows=2)

    assert sorted(store) == [(405, 0), (405, 1), (470, 0), (470, 1)]
    assert all(len(store[key]) == 0 for key in store)
    assert store.latest_s(470) is None


def test_points_must_arrive_in_time_order_for_a_known_trace() -> None:
    store = _store()

    assert store.accepts((470, 0), 1.0)
    store.append((470, 0), 1.0, 10.0)
    assert not store.accepts((470, 0), 1.0)  # repeated time
    assert not store.accepts((470, 0), 0.5)  # older
    assert store.accepts((470, 0), 1.5)
    assert not store.accepts((565, 0), 2.0)  # not shown
    assert not store.accepts((470, 3), 2.0)  # no such row


def test_latest_time_spans_rows() -> None:
    store = _store(rows=2)
    store.append((470, 0), 1.0, 1.0)
    store.append((470, 1), 2.5, 1.0)

    assert store.latest_s(470) == 2.5


def test_history_stays_bounded_and_keeps_extrema_and_sample_counts() -> None:
    store = _store(limit=200)
    times = np.arange(2_000) / 20.0
    values = np.full(len(times), 100.0)
    values[500] = 1_000.0  # one brief peak
    thinned = [
        store.append((470, 0), float(t), float(v)) for t, v in zip(times, values, strict=True)
    ]

    trace = store[(470, 0)]
    assert any(thinned) and trace.thinned
    assert len(trace) <= 200
    assert max(trace.values) == pytest.approx(1_000.0)  # the peak survives thinning
    assert sum(trace.weights) == pytest.approx(len(times))  # every sample is counted
    assert trace.latest_s == times[-1]
    assert trace.unthinned_from <= times[-1]


def test_a_pause_found_before_thinning_still_breaks_the_line() -> None:
    store = _store(limit=200)
    first = np.arange(0, 30, 0.05)
    second = np.arange(60, 90, 0.05)  # a 30 s restart gap
    for t in np.concatenate([first, second]):
        store.append((470, 0), float(t), 1.0)

    assert store[(470, 0)].gaps  # recorded while the samples were still dense
    times, values = store.render((470, 0), 0.0, 90.0, TraceView(), max_points=10_000)
    in_gap = (times > 31) & (times < 59)
    assert np.isnan(values[in_gap]).all() and in_gap.any()


def test_render_distinguishes_no_history_from_nothing_visible() -> None:
    store = _store()
    view = TraceView()

    assert store.render((470, 0), 0.0, 10.0, view, max_points=100) is None
    store.load((470, 0), [20.0, 21.0], [1.0, 2.0])
    times, values = store.render((470, 0), 0.0, 10.0, view, max_points=100)
    assert len(times) == len(values) == 0


def test_absolute_view_shows_the_samples() -> None:
    store = _store()
    store.load((470, 0), [0.0, 0.1, 0.2], [0.0, 10.0, 20.0])

    times, values = store.render((470, 0), 0.0, 1.0, TraceView(), max_points=100)

    assert list(times) == pytest.approx([0.0, 0.1, 0.2])
    assert list(values) == pytest.approx([0.0, 10.0, 20.0])


def test_static_dff_uses_the_median_of_the_opening_baseline() -> None:
    store = _store()
    store.load((470, 0), [0.0, 1.0, 2.0, 40.0], [100.0, 100.0, 100.0, 110.0])

    _times, values = store.render(
        (470, 0), 0.0, 50.0, TraceView(mode="dff", baseline_s=30.0), max_points=100
    )

    assert values[-1] == pytest.approx(10.0)
    assert values[0] == pytest.approx(0.0)


def test_static_dff_with_a_zero_baseline_shows_nothing_rather_than_infinity() -> None:
    store = _store()
    store.load((470, 0), [0.0, 1.0, 2.0], [0.0, 0.0, 5.0])

    _times, values = store.render(
        (470, 0), 0.0, 5.0, TraceView(mode="dff", baseline_s=1.5), max_points=100
    )

    assert np.isnan(values).all()


def test_control_fit_dff_removes_shared_artefacts() -> None:
    store = _store(wavelengths=(405, 470))
    times = np.arange(0, 60, 0.05)
    slow = 100.0 + 10.0 * np.sin(times / 10.0)
    store.load((405, 0), times, slow)
    store.load((470, 0), times, 2.0 * slow)

    _t, values = store.render(
        (470, 0), 0.0, 60.0, TraceView(mode="dff_fit", control_nm=405), max_points=100_000
    )

    assert np.nanmax(np.abs(values)) < 0.1


def test_control_fit_without_control_history_shows_nothing() -> None:
    store = _store(wavelengths=(405, 470))
    store.load((470, 0), [0.0, 1.0], [1.0, 2.0])

    _t, values = store.render(
        (470, 0), 0.0, 2.0, TraceView(mode="dff_fit", control_nm=405), max_points=100
    )

    assert np.isnan(values).all()


def test_smoothing_averages_samples() -> None:
    store = _store()
    times = np.arange(0, 10, 0.1)
    values = np.where(np.arange(len(times)) % 2 == 0, 90.0, 110.0)
    store.load((470, 0), times, values)

    _t, smoothed = store.render((470, 0), 5.0, 10.0, TraceView(smoothing_s=1.0), max_points=10_000)

    assert np.nanmax(np.abs(smoothed - 100.0)) < 1.5


def test_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown trace mode"):
        TraceView(mode="zscore")


def test_rendering_never_changes_the_history() -> None:
    store = _store(wavelengths=(405, 470))
    times = np.arange(0, 60, 0.05)
    store.load((405, 0), times, 100.0 + np.sin(times))
    store.load((470, 0), times, 200.0 + np.cos(times))
    before = np.array(store[(470, 0)].values)

    for mode in ("absolute", "dff", "dff_fit", "dff_rolling"):
        for smoothing_s in (0.0, 2.0):
            store.render(
                (470, 0),
                0.0,
                60.0,
                TraceView(mode=mode, smoothing_s=smoothing_s, baseline_s=10.0, control_nm=405),
                max_points=500,
            )

    assert np.array_equal(np.array(store[(470, 0)].values), before)
