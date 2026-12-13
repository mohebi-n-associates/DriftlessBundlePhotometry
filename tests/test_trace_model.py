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


def _thinned_pair(seconds: float = 3 * 3600.0, rate_hz: float = 10.0, limit: int = 4_000):
    """A long recording: a slow shared drift, a signal at 1.963 x control, both noisy."""

    rng = np.random.default_rng(7)
    times = np.arange(0.0, seconds, 1.0 / rate_hz)
    drift = 100.0 + 5.0 * np.sin(2 * np.pi * times / 1800.0)
    control = drift + rng.normal(0.0, 1.0, len(times))
    signal = 1.963 * drift + 20.0 + rng.normal(0.0, 2.0, len(times))
    store = _store(limit=limit, wavelengths=(405, 470))
    for t, c, s in zip(times, control, signal, strict=True):
        store.append((405, 0), float(t), float(c))
        store.append((470, 0), float(t), float(s))
    return store, times, signal


def test_control_fit_after_thinning_is_unbiased() -> None:
    store, times, _signal = _thinned_pair()
    trace = store[(470, 0)]
    assert trace.thinned and store[(405, 0)].thinned

    shown_t, dff = store.render(
        (470, 0),
        0.0,
        float(times[-1]),
        TraceView(mode="dff_fit", control_nm=405),
        max_points=100_000,
    )

    finite = np.isfinite(dff)
    shown_t, dff = shown_t[finite], dff[finite]
    values = np.frombuffer(trace.values, dtype=np.float32)
    f0 = values[np.searchsorted(trace.time_array(), shown_t)] / (1 + dff / 100)
    true_f0 = 1.963 * (100.0 + 5.0 * np.sin(2 * np.pi * shown_t / 1800.0)) + 20.0
    error_percent = (f0 - true_f0) / true_f0 * 100
    # Ten-minute means average out sample noise and leave any bias in the fitted slope.
    # Fitted on the kept extremes it was 1.2 %; on bucket averages it is under 0.1 %.
    bins = (shown_t // 600).astype(int)
    bias = [error_percent[bins == b].mean() for b in np.unique(bins)]
    assert max(np.abs(bias)) < 0.2


def test_static_baseline_after_thinning_is_exact() -> None:
    store, times, signal = _thinned_pair()
    baseline_s = 5.0
    exact = float(np.median(signal[times <= baseline_s].astype(np.float32)))

    rendered_t, dff = store.render(
        (470, 0),
        0.0,
        float(times[-1]),
        TraceView(mode="dff", baseline_s=baseline_s),
        max_points=100_000,
    )

    trace = store[(470, 0)]
    values = np.frombuffer(trace.values, dtype=np.float32)
    index = int(np.searchsorted(trace.time_array(), rendered_t[-1]))
    expected = (float(values[index]) - exact) / exact * 100.0
    assert dff[-1] == pytest.approx(expected, rel=1e-6)


def test_baseline_longer_than_the_kept_opening_uses_bucket_averages() -> None:
    store, times, signal = _thinned_pair(seconds=4 * 3600.0, limit=2_000)
    trace = store[(470, 0)]
    baseline_s = 3600.0
    assert trace.opening_times is not None and trace.opening_times[-1] < baseline_s

    _t, dff = store.render(
        (470, 0),
        0.0,
        float(times[-1]),
        TraceView(mode="dff", baseline_s=baseline_s),
        max_points=100_000,
    )
    true_median = float(np.median(signal[times <= baseline_s]))
    shown_f0 = float(np.frombuffer(trace.values, dtype=np.float32)[-1]) / (1 + dff[-1] / 100)

    assert shown_f0 == pytest.approx(true_median, rel=0.005)


def test_rolling_f0_after_thinning_follows_the_samples_not_their_extremes() -> None:
    rng = np.random.default_rng(3)
    store = _store(limit=4_000)
    times = np.arange(0.0, 3 * 3600.0, 0.1)
    # Skewed noise: the extremes' midpoint sits well away from the samples' median.
    values = 200.0 + rng.exponential(4.0, len(times))
    for t, v in zip(times, values, strict=True):
        store.append((470, 0), float(t), float(v))
    trace = store[(470, 0)]
    assert trace.thinned

    shown_t, dff = store.render(
        (470, 0),
        0.0,
        float(times[-1]),
        TraceView(mode="dff_rolling", baseline_s=600.0),
        max_points=100_000,
    )
    finite = np.isfinite(dff)
    kept = np.frombuffer(trace.values, dtype=np.float32)
    f0 = kept[np.searchsorted(trace.time_array(), shown_t[finite])] / (1 + dff[finite] / 100)

    # The rolling F0 is a median of bin means, so it sits near the samples' mean.
    assert np.median(f0) == pytest.approx(values.mean(), rel=0.01)
