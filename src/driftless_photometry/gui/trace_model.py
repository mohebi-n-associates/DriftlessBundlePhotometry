"""Qt-free live trace history and its display transformation.

``TraceStore`` keeps the display history of every (wavelength, ROI) trace shown in the
trace workspace, thins it to a bounded size, and turns a visible time span into the
points to draw: absolute, dF/F against a static baseline, a rolling F0, or a fitted
isosbestic control, smoothed or not, then reduced to the screen's resolution.

All of it is presentation state. The recorded samples go to the spool and the NWB files
unchanged; nothing here ever touches them. Because it needs no Qt, it is unit-tested
headless.
"""

from __future__ import annotations

from array import array
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from .trace_display import (
    MAX_HISTORY_POINTS,
    break_at_gaps,
    compact_history_with_means,
    downsample_min_max,
    fitted_control_f0,
    gap_midpoints,
    rolling_f0_for_display,
    trailing_mean,
)

OPENING_LIMIT = MAX_HISTORY_POINTS // 4
"""Raw opening samples each thinned trace keeps for an exact static dF/F baseline."""

TraceKey = tuple[int, int]
"""(wavelength in nm, ROI row index)."""

DFF_MODES = frozenset({"dff", "dff_fit", "dff_rolling"})
TRACE_MODES = frozenset({"absolute", *DFF_MODES})


@dataclass(frozen=True)
class TraceView:
    """How the operator asked to see the traces."""

    mode: str = "absolute"
    smoothing_s: float = 0.0
    """Trailing-mean window; 0 shows the samples (or kept extremes) themselves."""
    baseline_s: float = 30.0
    """Static dF/F: the opening span whose median is F0. Rolling dF/F: the F0 window."""
    control_nm: int | None = None
    """The isosbestic control trace shown, used by ``dff_fit``."""

    def __post_init__(self) -> None:
        if self.mode not in TRACE_MODES:
            raise ValueError(f"unknown trace mode {self.mode!r}")


@dataclass
class TraceHistory:
    """One trace's display history.

    Until it is first thinned every point is one sample. Thinning keeps bucket extremes,
    so brief peaks stay visible, and records each kept point's bucket average
    (``means``) and how many samples it stands for (``weights``), so smoothing can
    average the samples rather than the extremes. Pauses are found before thinning
    spreads the old points apart: ``gaps`` holds their midpoints, and ``unthinned_from``
    is where unthinned samples begin.

    The first thinning also keeps the trace's opening samples raw (``opening_times``,
    ``opening_values``, at most ``OPENING_LIMIT``), so a static dF/F baseline over the
    opening seconds stays exact however long the recording runs. Its median over kept
    extremes drifted by up to 3.4 % after three hours on a flat trace.
    """

    times: array = field(default_factory=lambda: array("d"))
    values: array = field(default_factory=lambda: array("f"))
    means: array | None = None
    weights: array | None = None
    gaps: list[float] = field(default_factory=list)
    unthinned_from: float = -np.inf
    opening_times: NDArray[np.float64] | None = None
    opening_values: NDArray[np.float32] | None = None

    def __len__(self) -> int:
        return len(self.times)

    @property
    def thinned(self) -> bool:
        """Whether some points stand for several samples (thinned or aggregated)."""

        return self.means is not None

    @property
    def latest_s(self) -> float | None:
        return self.times[-1] if self.times else None

    def accepts(self, timestamp_s: float) -> bool:
        """Points must arrive in time order; a repeated or older time is not drawn."""

        return not self.times or timestamp_s > self.times[-1]

    def append(
        self,
        timestamp_s: float,
        value: float,
        *,
        limit: int,
        mean: float | None = None,
        weight: float = 1.0,
    ) -> bool:
        """Add one point; True when this thinned the history to stay within ``limit``.

        A point standing for several samples (``weight``, averaging ``mean``) arrives
        when the display fell behind; it makes the history keep averages from then on.
        """

        if self.means is None and (weight != 1.0 or (mean is not None and mean != value)):
            self.means = array("f", self.values)
            self.weights = array("f", [1.0]) * len(self.values)
        self.times.append(timestamp_s)
        self.values.append(value)
        if self.means is not None and self.weights is not None:
            self.means.append(value if mean is None else mean)
            self.weights.append(weight)
        if len(self.times) <= limit:
            return False
        self._thin(limit // 2)
        return True

    def _thin(self, budget: int) -> None:
        history = self.time_array()
        if self.opening_times is None:
            count = min(len(history), OPENING_LIMIT)
            self.opening_times = history[:count].copy()
            # Averages: the samples themselves, unless the display mailbox aggregated some.
            opening = self.values if self.means is None else self.means
            self.opening_values = np.frombuffer(opening, dtype=np.float32)[:count].copy()
        unthinned = history[int(np.searchsorted(history, self.unthinned_from, side="left")) :]
        self.gaps.extend(gap_midpoints(unthinned).tolist())
        values = np.asarray(self.values)
        x, y, means, weights = compact_history_with_means(
            history,
            values,
            values if self.means is None else np.asarray(self.means),
            np.ones(len(values)) if self.weights is None else np.asarray(self.weights),
            budget,
        )
        # Compaction keeps the newest sample, so samples after it are unthinned.
        self.unthinned_from = float(x[-1])
        self.times = array("d", x)
        self.values = array("f", y)
        self.means = array("f", means)
        self.weights = array("f", weights)

    def time_array(self) -> NDArray[np.float64]:
        return np.frombuffer(self.times, dtype=np.float64)

    def value_array(self, *, averages: bool) -> tuple[NDArray[np.float32], NDArray | None]:
        """Display values, and how many samples each stands for (None: one each).

        ``averages`` gives each thinned point its bucket's average, for smoothed views;
        otherwise thinned points are the bucket extremes, so brief peaks stay visible.
        """

        if averages and self.means is not None and self.weights is not None:
            return (
                np.frombuffer(self.means, dtype=np.float32),
                np.frombuffer(self.weights, dtype=np.float32),
            )
        return np.frombuffer(self.values, dtype=np.float32), None


class TraceStore:
    """Every trace shown in the workspace, keyed by (wavelength, ROI row)."""

    def __init__(self, *, history_limit: int = MAX_HISTORY_POINTS) -> None:
        if history_limit < 4:
            raise ValueError("history_limit must allow at least four points")
        self.history_limit = history_limit
        self._traces: dict[TraceKey, TraceHistory] = {}

    def reset(self, wavelengths: Iterable[int], roi_count: int) -> None:
        """Start empty traces for every enabled wavelength of every ROI row."""

        self._traces = {
            (int(wavelength), index): TraceHistory()
            for index in range(roi_count)
            for wavelength in wavelengths
        }

    def __contains__(self, key: object) -> bool:
        return key in self._traces

    def __getitem__(self, key: TraceKey) -> TraceHistory:
        return self._traces[key]

    def __iter__(self) -> Iterator[TraceKey]:
        return iter(self._traces)

    def __len__(self) -> int:
        return len(self._traces)

    def load(self, key: TraceKey, times: Iterable[float], values: Iterable[float]) -> None:
        """Replace one trace with unthinned samples (display restore, tests)."""

        self._traces[key] = TraceHistory(times=array("d", times), values=array("f", values))

    def accepts(self, key: TraceKey, timestamp_s: float) -> bool:
        """Whether a point for ``key`` at this time can be drawn."""

        trace = self._traces.get(key)
        return trace is not None and trace.accepts(timestamp_s)

    def append(
        self,
        key: TraceKey,
        timestamp_s: float,
        value: float,
        *,
        mean: float | None = None,
        weight: float = 1.0,
    ) -> bool:
        """Add a point ``accepts`` allowed; True when it thinned that trace's history."""

        return self._traces[key].append(
            timestamp_s, value, limit=self.history_limit, mean=mean, weight=weight
        )

    def latest_s(self, wavelength: int) -> float | None:
        """The newest time drawn at ``wavelength`` across ROI rows."""

        latest = [
            trace.latest_s
            for (trace_nm, _row), trace in self._traces.items()
            if trace_nm == wavelength and trace.latest_s is not None
        ]
        return max(latest) if latest else None

    def render(
        self,
        key: TraceKey,
        start_s: float,
        stop_s: float,
        view: TraceView,
        *,
        max_points: int,
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]] | None:
        """The points to draw for one trace over ``[start_s, stop_s]``.

        None when the trace has no history yet (leave its curve as it is); empty arrays
        when nothing falls inside the span. Values are display-only.
        """

        trace = self._traces[key]
        if not trace.times:
            return None
        times = trace.time_array()
        first_index = int(np.searchsorted(times, start_s, side="left"))
        stop_index = int(np.searchsorted(times, stop_s, side="right"))
        if first_index >= stop_index:
            empty = np.array([], dtype=np.float64)
            return empty, empty
        selected_times = times[first_index:stop_index]
        values = self._display_values(key, trace, first_index, stop_index, view)
        display_times, display_values = downsample_min_max(
            selected_times, values, first_index=first_index, max_points=max_points
        )
        # A restart or other pause leaves a break in the line, not a straight join.
        unthinned = selected_times[
            int(np.searchsorted(selected_times, trace.unthinned_from, side="left")) :
        ]
        return break_at_gaps(
            unthinned,
            display_times,
            display_values,
            known_gaps_s=np.asarray(trace.gaps),
        )

    def _display_values(
        self,
        key: TraceKey,
        trace: TraceHistory,
        first_index: int,
        stop_index: int,
        view: TraceView,
    ) -> NDArray:
        wavelength, row = key
        times = trace.time_array()
        selected_times = times[first_index:stop_index]
        smoothing_window_s = view.smoothing_s
        smoothing = smoothing_window_s > 0
        # Smoothed views average samples, so thinned history contributes its bucket
        # averages; unsmoothed views show the kept extremes, so brief peaks stay.
        all_values, weights = trace.value_array(averages=smoothing)
        values: NDArray
        smoothing_start = first_index
        if smoothing:
            smoothing_start_s = times[first_index] - smoothing_window_s
            smoothing_start = int(np.searchsorted(times, smoothing_start_s, side="left"))
            smoothed = trailing_mean(
                times[smoothing_start:stop_index],
                all_values[smoothing_start:stop_index],
                window_s=smoothing_window_s,
                weights=None if weights is None else weights[smoothing_start:stop_index],
            )
            values = smoothed[first_index - smoothing_start :]
        else:
            values = all_values[first_index:stop_index]
        control = view.control_nm
        if view.mode == "dff_fit" and control is not None and wavelength != control:
            if smoothing:
                # F0 follows the raw control sample by sample, so it is smoothed like the
                # signal; otherwise control noise passes straight into dF/F.
                lead_times = times[smoothing_start:stop_index]
                lead_f0 = self._fitted_f0(trace, (control, row), lead_times)
                fitted_f0 = (
                    None
                    if lead_f0 is None
                    else trailing_mean(
                        lead_times,
                        lead_f0,
                        window_s=smoothing_window_s,
                        weights=None if weights is None else weights[smoothing_start:stop_index],
                    )[first_index - smoothing_start :]
                )
            else:
                fitted_f0 = self._fitted_f0(trace, (control, row), selected_times)
            if fitted_f0 is None:
                return np.full(len(values), np.nan, dtype=np.float64)
            with np.errstate(divide="ignore", invalid="ignore"):
                values = (values.astype(np.float64) - fitted_f0) / fitted_f0 * 100.0
            values[~np.isfinite(values)] = np.nan
        elif view.mode == "dff_rolling":
            window_s = view.baseline_s
            # Only the visible span and one window before it can affect what is shown.
            # F0 comes from bucket averages: a median of kept extremes is biased by noise.
            low = int(np.searchsorted(times, selected_times[0] - window_s, side="left"))
            averages = trace.value_array(averages=True)[0]
            f0 = rolling_f0_for_display(
                times[low:stop_index], averages[low:stop_index], window_s, selected_times
            )
            with np.errstate(divide="ignore", invalid="ignore"):
                values = (values.astype(np.float64) - f0) / f0 * 100.0
            values[~np.isfinite(values)] = np.nan
        elif view.mode in DFF_MODES:
            baseline = self._static_baseline(trace, view)
            if np.isfinite(baseline) and abs(baseline) > np.finfo(np.float32).eps:
                values = (values.astype(np.float64) - baseline) / baseline * 100.0
            else:
                values = np.full(len(values), np.nan, dtype=np.float64)
        return values

    @staticmethod
    def _static_baseline(trace: TraceHistory, view: TraceView) -> float:
        """Median of the opening ``baseline_s`` seconds, from raw samples when kept."""

        times = trace.time_array()
        stop_s = times[0] if trace.opening_times is None else trace.opening_times[0]
        stop_s += view.baseline_s
        weights: NDArray | None = None
        values: NDArray
        if (
            trace.opening_times is not None
            and trace.opening_values is not None
            and stop_s <= trace.opening_times[-1]
        ):
            window_times, values = trace.opening_times, trace.opening_values
        elif trace.thinned:
            # A baseline longer than the kept opening: the weighted median of the bucket
            # averages, never of the kept extremes.
            window_times = times
            values, weights = trace.value_array(averages=True)
        else:
            window_times, values = times, trace.value_array(averages=False)[0]
        stop = max(1, int(np.searchsorted(window_times, stop_s, side="right")))
        window_times, values = window_times[:stop], values[:stop]
        if weights is not None:
            weights = weights[:stop]
        if view.smoothing_s > 0:
            values = trailing_mean(window_times, values, window_s=view.smoothing_s, weights=weights)
        return _weighted_median(values, weights)

    def _fitted_f0(
        self, trace: TraceHistory, control_key: TraceKey, at_times: NDArray[np.float64]
    ) -> NDArray[np.float64] | None:
        """The control fitted to ``trace``, on bucket averages weighted by sample count."""

        control = self._traces.get(control_key)
        if control is None or not control.times:
            return None
        signal_values, signal_weights = trace.value_array(averages=True)
        return fitted_control_f0(
            trace.time_array(),
            signal_values,
            control.time_array(),
            control.value_array(averages=True)[0],
            at_times,
            signal_weights=signal_weights,
        )


def _weighted_median(values: NDArray, weights: NDArray | None) -> float:
    finite = np.isfinite(values)
    if weights is None:
        return float(np.median(values[finite])) if finite.any() else np.nan
    finite &= np.isfinite(weights) & (weights > 0)
    if not finite.any():
        return np.nan
    order = np.argsort(values[finite], kind="stable")
    sorted_values = np.asarray(values[finite], dtype=np.float64)[order]
    cumulative = np.cumsum(np.asarray(weights[finite], dtype=np.float64)[order])
    half = cumulative[-1] / 2.0
    index = int(np.searchsorted(cumulative, half, side="left"))
    if np.isclose(cumulative[index], half) and index + 1 < len(sorted_values):
        return float((sorted_values[index] + sorted_values[index + 1]) / 2.0)
    return float(sorted_values[index])
