"""Display decimation edge cases (audit G-L11): duplicates, NaN breaks, and weights."""

from __future__ import annotations

import gc
import weakref
from pathlib import Path

import numpy as np
import pytest

from driftless_photometry.acquisition import AcquisitionProgress
from driftless_photometry.config import demo_config
from driftless_photometry.domain import TraceSample
from driftless_photometry.gui.display_mailbox import DisplayMailbox
from driftless_photometry.gui.trace_display import downsample_min_max
from driftless_photometry.gui.trace_model import TraceStore
from driftless_photometry.live_trace import LiveTracePoint


def test_a_bucket_whose_extrema_are_one_sample_gives_one_point() -> None:
    times = np.arange(4_000, dtype=np.float64)
    values = np.full(len(times), 5.0)  # every bucket is flat: minimum and maximum coincide

    display_times, _ = downsample_min_max(times, values, first_index=0, max_points=100)

    assert len(np.unique(display_times)) == len(display_times)


def test_nans_inside_a_bucket_still_break_the_line() -> None:
    times = np.arange(4_000, dtype=np.float64)
    values = np.sin(times / 50.0)
    values[1_000:1_003] = np.nan  # a short dF/F gap, far narrower than one bucket

    display_times, display_values = downsample_min_max(times, values, first_index=0, max_points=200)

    nan_times = display_times[np.isnan(display_values)]
    assert len(nan_times) == 1 and nan_times[0] == 1_000.0
    assert len(display_times) <= 200
    assert np.all(np.diff(display_times) > 0)  # still in time order


def test_an_all_nan_bucket_breaks_the_line_too() -> None:
    times = np.arange(4_000, dtype=np.float64)
    values = np.ones(len(times))
    values[1_024:1_536] = np.nan

    display_times, display_values = downsample_min_max(times, values, first_index=0, max_points=60)

    gap = (display_times >= 1_024) & (display_times < 1_536)
    assert gap.any() and np.isnan(display_values[gap]).all()
    assert len(display_times) <= 60


def test_finite_traces_keep_the_full_two_point_budget() -> None:
    times = np.arange(10_000, dtype=np.float64)
    values = np.sin(times / 7.0)

    display_times, _ = downsample_min_max(times, values, first_index=0, max_points=400)

    assert 300 < len(display_times) <= 400


def test_mailbox_aggregation_keeps_bucket_averages_and_sample_counts(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    mailbox = DisplayMailbox(config)
    wavelength = config.enabled_channels[0].wavelength_nm
    rng = np.random.default_rng(1)
    values = 100.0 + rng.exponential(5.0, 6_000)
    image = np.zeros((24, 32), dtype=np.uint16)
    for index, value in enumerate(values):
        sample = TraceSample(
            index / 120,
            index,
            index,
            index * 8333,
            wavelength,
            np.asarray([value], dtype=np.float32),
            np.zeros(1, dtype=np.float32),
        )
        mailbox.publish(AcquisitionProgress(index + 1, sample, image))

    points = mailbox.take().points

    assert len(points) <= mailbox.MAX_POINTS
    weights = np.array([p.weight for p in points])
    assert weights.sum() == pytest.approx(len(values))
    weighted_mean = np.sum([p.average * p.weight for p in points]) / weights.sum()
    assert weighted_mean == pytest.approx(values.mean(), rel=1e-4)


def test_aggregated_points_make_the_trace_history_keep_averages() -> None:
    store = TraceStore(history_limit=1_000)
    store.reset((470,), 1)
    store.append((470, 0), 0.0, 10.0)
    store.append((470, 0), 1.0, 30.0, mean=20.0, weight=4.0)
    store.append((470, 0), 2.0, 12.0)

    trace = store[(470, 0)]
    assert trace.thinned
    assert list(trace.means) == [10.0, 20.0, 12.0]
    assert list(trace.weights) == [1.0, 4.0, 1.0]
    assert list(trace.values) == [10.0, 30.0, 12.0]  # extremes still drawn unsmoothed


@pytest.mark.parametrize("bad", [{"weight": 0.0}, {"weight": float("nan")}, {"mean": np.inf}])
def test_live_trace_points_refuse_impossible_weights(bad: dict) -> None:
    with pytest.raises(ValueError):
        LiveTracePoint(0.0, "fiber-1", 470, 1.0, **bad)


def test_slow_display_has_one_notification_bounded_images_and_preserved_extrema(tmp_path: Path):
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    mailbox = DisplayMailbox(config)
    refs, notifications = [], 0
    wavelength = config.enabled_channels[0].wavelength_nm
    for index in range(5000):
        image = np.full((24, 32), index, dtype=np.uint16)
        refs.append(weakref.ref(image))
        value = 100_000.0 if index == 123 else 100.0
        sample = TraceSample(
            index / 120,
            index,
            index,
            index * 8333,
            wavelength,
            np.asarray([value], dtype=np.float32),
            np.zeros(1, dtype=np.float32),
        )
        notifications += mailbox.publish(AcquisitionProgress(index + 1, sample, image))
    gc.collect()
    assert notifications == 1
    assert sum(ref() is not None for ref in refs) == 1
    batch = mailbox.take()
    assert batch.images[0].frame_count == 5000
    assert len(batch.points) <= mailbox.MAX_POINTS
    assert max(point.value for point in batch.points) == 100_000
    assert batch.aggregated
    assert mailbox.take().images == ()
