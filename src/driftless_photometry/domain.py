"""Runtime records passed between acquisition services."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from numpy.typing import DTypeLike, NDArray

from .config import Wavelength
from .provenance import RuntimeProvenance

WavelengthSource = Literal["controller", "phase_derived"]
"""How an exposure's wavelength is known.

``controller`` means the timing controller reported it for that exposure.
``phase_derived`` means it was derived from camera identity and the sequence position
after a sequencer restart; only the RWD system does this (see the agent contract).
"""
WAVELENGTH_SOURCE_CODES: dict[str, int] = {"controller": 0, "phase_derived": 1}
"""How spools and NWB files store each exposure's wavelength source, as one small integer."""
WAVELENGTH_SOURCE_NAMES: dict[int, str] = {
    code: name for name, code in WAVELENGTH_SOURCE_CODES.items()
}


@dataclass(frozen=True, slots=True)
class ExposureRecord:
    """One camera exposure on the shared session clock.

    ``commanded_voltage_v`` is set by the Custom system and ``commanded_power_percent``
    by RWD hardware. ``controller_tick_us`` is the controller's own tick on Custom
    hardware; RWD exposures carry ticks derived from the board's trigger grid.
    """

    sequence: int
    timestamp_s: float
    controller_tick_us: int
    wavelength_nm: Wavelength
    commanded_voltage_v: float | None
    commanded_power_percent: float | None = None
    camera_index: int = 1
    wavelength_source: WavelengthSource = "controller"

    def __post_init__(self) -> None:
        if self.camera_index < 1:
            raise ValueError("camera_index starts at 1")
        if (self.commanded_voltage_v is None) == (self.commanded_power_percent is None):
            raise ValueError("an exposure commands either a voltage or a power percentage")


@dataclass(frozen=True, slots=True)
class FramePacket:
    """One camera frame in `[y, x]` orientation."""

    frame_id: int
    image: NDArray[np.uint16]
    exposure: ExposureRecord
    host_received_s: float
    camera_timestamp_ns: int | None = None
    """The camera's own hardware timestamp, when the camera reports one."""

    def __post_init__(self) -> None:
        if self.frame_id < 0:
            raise ValueError("frame_id must be non-negative")
        if self.image.dtype != np.uint16:
            raise TypeError("camera image must have dtype uint16")
        if self.image.ndim != 2:
            raise ValueError("camera image must be two-dimensional [y, x]")


@dataclass(frozen=True, slots=True)
class TTLEdge:
    timestamp_s: float
    controller_tick_us: int
    line: int
    label: str
    edge: str
    new_level: bool
    sequence: int

    def __post_init__(self) -> None:
        if self.line not in range(1, 5):
            raise ValueError("TTL line must be between 1 and 4")
        if self.edge not in {"rising", "falling"}:
            raise ValueError("edge must be rising or falling")


@dataclass(frozen=True, slots=True)
class TraceSample:
    timestamp_s: float
    frame_id: int
    sequence: int
    controller_tick_us: int
    wavelength_nm: Wavelength
    values: NDArray[np.float32]
    saturation_fractions: NDArray[np.float32]


class Column(Sequence):
    """A per-frame column held as one NumPy array, used like a read-only list.

    A long recording has millions of exposures. As Python lists of boxed numbers and
    per-frame objects, each exposure took about 930 bytes, so a 22 h session would need
    about 9 GB; as columns of narrow dtypes it takes about 80 bytes plus 8 per ROI.
    Indexing returns Python scalars (or a row, for 2-D columns), ``np.asarray`` shares
    the array without copying, and a column equals any sequence with the same items.

    ``append`` adds one item in amortized constant time, into spare capacity that
    doubles when it runs out; a 2-D column created without a row shape takes it from
    its first row.
    """

    __slots__ = ("_buffer", "_length")

    def __init__(self, array: np.ndarray) -> None:
        self._buffer = array
        self._length = len(array)

    @classmethod
    def empty(cls, dtype: DTypeLike, *, rows: bool = False) -> Column:
        """An empty column of ``dtype``; with ``rows``, of 1-D rows sized by the first."""

        return cls(np.empty((0, 0) if rows else (0,), dtype=dtype))

    @property
    def array(self) -> np.ndarray:
        """The items, as a view that later appends do not change."""

        return self._buffer[: self._length]

    @property
    def dtype(self) -> np.dtype:
        return self._buffer.dtype

    def append(self, value: object) -> None:
        row = np.asarray(value, dtype=self._buffer.dtype)
        row_shape = self._buffer.shape[1:]
        if row.shape != row_shape:
            if self._length or row.ndim != len(row_shape):
                raise ValueError(f"column rows have shape {row_shape}, not {row.shape}")
            self._buffer = np.empty((0, *row.shape), dtype=self._buffer.dtype)
        if self._length == len(self._buffer):
            grown = np.empty((max(16, 2 * self._length), *row.shape), dtype=self._buffer.dtype)
            grown[: self._length] = self._buffer[: self._length]
            self._buffer = grown
        self._buffer[self._length] = row
        self._length += 1

    def __len__(self) -> int:
        return self._length

    def __getitem__(self, index):
        item = self.array[index]
        if isinstance(index, slice):
            return Column(item)
        return item if item.ndim else item.item()

    def __iter__(self):
        if self._buffer.ndim == 1:
            return iter(self.array.tolist())
        return iter(self.array)

    def __array__(self, dtype=None, copy=None):
        array = self.array if dtype is None else self.array.astype(dtype, copy=False)
        return array.copy() if copy else array

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Column):
            other = other.array
        elif not isinstance(other, (Sequence, np.ndarray)) or isinstance(other, str):
            return NotImplemented
        other_array = np.asarray(other)
        return self.array.shape == other_array.shape and bool(
            np.array_equal(self.array, other_array)
        )

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.array!r})"


_SOURCE_NAME_ARRAY = np.asarray(
    [WAVELENGTH_SOURCE_NAMES[code] for code in sorted(WAVELENGTH_SOURCE_NAMES)], dtype=object
)


class WavelengthSourceColumn(Column):
    """Each exposure's wavelength source, held as one ``uint8`` code and read as its name.

    Items, iteration, ``np.asarray`` and equality use the names (``"controller"``,
    ``"phase_derived"``); ``codes`` is the stored code array, as NWB files store it.
    """

    __slots__ = ()

    def __init__(self, codes: np.ndarray | None = None) -> None:
        codes = np.empty(0, dtype=np.uint8) if codes is None else codes
        if codes.dtype != np.uint8 or codes.ndim != 1:
            raise TypeError("wavelength source codes are a 1-D uint8 array")
        if len(codes) and int(codes.max()) >= len(_SOURCE_NAME_ARRAY):
            raise ValueError("unknown wavelength source code")
        super().__init__(codes)

    @property
    def codes(self) -> NDArray[np.uint8]:
        return self.array

    def append(self, value: object) -> None:
        if value not in WAVELENGTH_SOURCE_CODES:
            raise ValueError(f"unknown wavelength source {value!r}")
        super().append(WAVELENGTH_SOURCE_CODES[str(value)])

    def __getitem__(self, index):
        if isinstance(index, slice):
            return WavelengthSourceColumn(self.array[index])
        return WAVELENGTH_SOURCE_NAMES[int(self.array[index])]

    def __iter__(self):
        return iter(_SOURCE_NAME_ARRAY[self.array].tolist())

    def __array__(self, dtype=None, copy=None):
        return _SOURCE_NAME_ARRAY[self.array]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, WavelengthSourceColumn):
            return bool(np.array_equal(self.array, other.array))
        if not isinstance(other, (Sequence, np.ndarray)) or isinstance(other, str):
            return NotImplemented
        return list(self) == list(other)

    __hash__ = None  # type: ignore[assignment]


class TraceColumns(Sequence):
    """One wavelength's trace samples: a view of the frame columns of that wavelength.

    Nothing is copied until it is read: each column property selects the wavelength's
    frames, in exposure order, from the shared per-frame columns. Items are built as
    ``TraceSample``s. ``values`` and ``saturation_fractions`` are ``[time, roi]`` arrays.
    """

    __slots__ = ("_data", "_rows", "wavelength_nm")

    def __init__(self, data: AcquisitionData, wavelength_nm: Wavelength) -> None:
        self._data = data
        self.wavelength_nm = wavelength_nm
        self._rows: NDArray[np.intp] | None = None

    @property
    def rows(self) -> NDArray[np.intp]:
        """The indices of this wavelength's frames among all frames."""

        if self._rows is None:
            wavelengths = self._data.frame_wavelengths_nm.array
            self._rows = np.flatnonzero(wavelengths == int(self.wavelength_nm))
        return self._rows

    def _select(self, column: Column) -> np.ndarray:
        return column.array[self.rows]

    @property
    def timestamps_s(self) -> NDArray[np.float64]:
        return self._select(self._data.frame_timestamps_s)

    @property
    def frame_ids(self) -> NDArray[np.int64]:
        return self._select(self._data.frame_ids)

    @property
    def sequences(self) -> NDArray[np.int64]:
        return self._select(self._data.frame_sequences)

    @property
    def controller_ticks_us(self) -> NDArray[np.int64]:
        return self._select(self._data.frame_ticks_us)

    @property
    def values(self) -> NDArray[np.float32]:
        return self._select(self._data.frame_values)

    @property
    def saturation_fractions(self) -> NDArray[np.float32]:
        return self._select(self._data.frame_saturation_fractions)

    def roi_values(self, roi_index: int) -> NDArray[np.float32]:
        """One ROI's values, without selecting every ROI's first."""

        return self._data.frame_values.array[self.rows, roi_index]

    def __len__(self) -> int:
        if self._rows is None:
            wavelengths = self._data.frame_wavelengths_nm.array
            return int(np.count_nonzero(wavelengths == int(self.wavelength_nm)))
        return len(self._rows)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        row = int(self.rows[index])
        data = self._data
        return TraceSample(
            timestamp_s=float(data.frame_timestamps_s.array[row]),
            frame_id=int(data.frame_ids.array[row]),
            sequence=int(data.frame_sequences.array[row]),
            controller_tick_us=int(data.frame_ticks_us.array[row]),
            wavelength_nm=self.wavelength_nm,
            values=data.frame_values.array[row],
            saturation_fractions=data.frame_saturation_fractions.array[row],
        )


class TraceViews(Mapping):
    """Every wavelength's ``TraceColumns``, built when looked up."""

    __slots__ = ("_data",)

    def __init__(self, data: AcquisitionData) -> None:
        self._data = data

    def __getitem__(self, wavelength: Wavelength) -> TraceColumns:
        try:
            return TraceColumns(self._data, Wavelength(wavelength))
        except ValueError:
            raise KeyError(wavelength) from None

    def __iter__(self):
        return iter(Wavelength)

    def __len__(self) -> int:
        return len(Wavelength)


def trace_timestamps(samples: TraceColumns) -> NDArray[np.float64]:
    """Every sample's timestamp."""

    return np.asarray(samples.timestamps_s, dtype=np.float64)


def trace_values(samples: TraceColumns, expected_rois: int) -> NDArray[np.float32]:
    """Every sample's per-ROI values as a ``[time, roi]`` array."""

    values = np.asarray(samples.values, dtype=np.float32)
    if not len(values):
        return np.empty((0, expected_rois), dtype=np.float32)
    if values.shape[1:] != (expected_rois,):
        raise ValueError("trace sample ROI count does not match configuration")
    return values


@dataclass(frozen=True, slots=True)
class DroppedFrameEvent:
    timestamp_s: float
    expected_sequence: int
    observed_sequence: int
    missing_count: int
    reason: str = "controller sequence gap"


@dataclass(frozen=True, slots=True)
class InvalidTimeInterval:
    """A continuous session span whose scientific validity is compromised."""

    start_time_s: float
    stop_time_s: float
    reason: str
    source_event: str

    def __post_init__(self) -> None:
        if not np.isfinite(self.start_time_s) or not np.isfinite(self.stop_time_s):
            raise ValueError("invalid-time bounds must be finite")
        if self.start_time_s < 0 or self.stop_time_s < self.start_time_s:
            raise ValueError("invalid-time bounds must be ordered and non-negative")
        if not self.reason or not self.source_event:
            raise ValueError("invalid-time reason and source_event are required")


@dataclass(frozen=True, slots=True)
class SystemEvent:
    """A timestamped lifecycle or fault event with stable classification."""

    timestamp_s: float
    event: str
    detail: str = ""

    def __post_init__(self) -> None:
        if not np.isfinite(self.timestamp_s) or self.timestamp_s < 0:
            raise ValueError("system-event timestamp must be finite and non-negative")
        if not self.event:
            raise ValueError("system-event classification is required")


EVENT_MARK_SOURCES = frozenset({"key", "button", "ttl", "output", "note"})
NOTE_MAX_CHARACTERS = 1000


@dataclass(frozen=True, slots=True)
class EventMark:
    """A named experimental event: a marker the operator set, or a classified TTL pulse.

    Keyboard and button marks are timed on the host clock, mapped onto session time
    through the most recent camera frame. TTL marks take their pulse's rising edge.
    Output marks are the trains DBF drove on a TTL output, such as optogenetic
    stimulation, host-timed; ``duration_s`` is the train's planned length. Notes are
    the operator's timestamped text, host-timed like markers, for one ROI
    (``fiber_id``) or, when ``fiber_id`` is empty, for every ROI.
    """

    timestamp_s: float
    name: str
    source: str
    detail: str = ""
    duration_s: float = 0.0
    fiber_id: str = ""
    ttl_line: int = 0
    """The TTL input a named TTL event came from; 0 for every other source."""

    def __post_init__(self) -> None:
        if not np.isfinite(self.timestamp_s) or self.timestamp_s < 0:
            raise ValueError("event-mark timestamp must be finite and non-negative")
        if not self.name:
            raise ValueError("event marks need a name")
        if self.source not in EVENT_MARK_SOURCES:
            raise ValueError(f"event-mark source must be one of {sorted(EVENT_MARK_SOURCES)}")
        if not np.isfinite(self.duration_s) or self.duration_s < 0:
            raise ValueError("event-mark duration must be finite and non-negative")
        if self.source == "note" and len(self.name) > NOTE_MAX_CHARACTERS:
            raise ValueError(f"notes hold at most {NOTE_MAX_CHARACTERS} characters")

    def applies_to(self, fiber_id: str) -> bool:
        """Whether this mark belongs with ``fiber_id``'s data (all marks but other ROIs' notes)."""

        return not self.fiber_id or self.fiber_id == fiber_id


def _or_nan(value: float | None) -> float:
    return float("nan") if value is None else float(value)


MEAN_REFERENCE_START_S = 5.0
"""Mean reference images start this far into a recording, once the LEDs have settled."""
MEAN_REFERENCE_FRAMES = 10


@dataclass(frozen=True, slots=True)
class MeanReferenceImage:
    """The mean of ``frames`` consecutive camera frames of one wavelength (derived)."""

    image: NDArray[np.uint16]
    first_s: float
    last_s: float
    frames: int

    def describe(self, wavelength_nm: int) -> str:
        return (
            f"Mean of {self.frames} consecutive {wavelength_nm} nm frames from "
            f"{self.first_s:.3f} to {self.last_s:.3f} s, rounded to uint16; derived."
        )


def _empty(dtype: DTypeLike, *, rows: bool = False) -> Callable[[], Column]:
    return lambda: Column.empty(dtype, rows=rows)


@dataclass(slots=True)
class AcquisitionData:
    """Completed non-frame session data used by the NWB finalizer.

    Per-frame data are columns (``Column``), one NumPy array per field in narrow dtypes,
    in exposure order. ``traces`` presents them per wavelength without copying.
    """

    ttl_edges: list[TTLEdge] = field(default_factory=list)
    dropped_frames: list[DroppedFrameEvent] = field(default_factory=list)
    invalid_times: list[InvalidTimeInterval] = field(default_factory=list)
    system_events: list[SystemEvent] = field(default_factory=list)
    event_marks: list[EventMark] = field(default_factory=list)
    mean_reference_images: dict[Wavelength, MeanReferenceImage] = field(default_factory=dict)
    session_log: str = ""
    """Human-readable session log; written into every NWB and each animal folder."""
    frame_ids: Column = field(default_factory=_empty(np.int64))
    frame_timestamps_s: Column = field(default_factory=_empty(np.float64))
    frame_sequences: Column = field(default_factory=_empty(np.int64))
    frame_ticks_us: Column = field(default_factory=_empty(np.int64))
    frame_wavelengths_nm: Column = field(default_factory=_empty(np.uint16))
    frame_commanded_voltages_v: Column = field(default_factory=_empty(np.float64))
    """Commanded LED voltage per frame; NaN where the system commands percent."""
    frame_commanded_power_percent: Column = field(default_factory=_empty(np.float64))
    """Commanded LED power per frame; NaN where the system commands volts."""
    frame_camera_indices: Column = field(default_factory=_empty(np.uint8))
    frame_wavelength_sources: WavelengthSourceColumn = field(default_factory=WavelengthSourceColumn)
    frame_camera_timestamps_ns: Column = field(default_factory=_empty(np.int64))
    """The camera's own hardware timestamp per frame; -1 where none was reported."""
    frame_host_received_s: Column = field(default_factory=_empty(np.float64))
    frame_values: Column = field(default_factory=_empty(np.float32, rows=True))
    """Each frame's raw ROI trace values, ``[frame, roi]``."""
    frame_saturation_fractions: Column = field(default_factory=_empty(np.float32, rows=True))
    """Each frame's per-ROI saturated-pixel fraction, ``[frame, roi]``."""
    frame_saved_indices: Column = field(default_factory=_empty(np.int64))
    runtime_provenance: RuntimeProvenance | None = None

    @property
    def traces(self) -> TraceViews:
        """Each wavelength's trace samples, as views of the frame columns."""

        return TraceViews(self)

    def append_frame(self, packet: FramePacket, sample: TraceSample, saved_index: int) -> None:
        """Add one frame and its trace sample, which must describe the same exposure."""

        exposure = packet.exposure
        if (
            sample.wavelength_nm != exposure.wavelength_nm
            or sample.timestamp_s != exposure.timestamp_s
            or sample.frame_id != packet.frame_id
            or sample.sequence != exposure.sequence
            or sample.controller_tick_us != exposure.controller_tick_us
        ):
            raise ValueError("trace sample does not describe its frame's exposure")
        self.frame_ids.append(packet.frame_id)
        self.frame_timestamps_s.append(exposure.timestamp_s)
        self.frame_sequences.append(exposure.sequence)
        self.frame_ticks_us.append(exposure.controller_tick_us)
        self.frame_wavelengths_nm.append(int(exposure.wavelength_nm))
        self.frame_commanded_voltages_v.append(_or_nan(exposure.commanded_voltage_v))
        self.frame_commanded_power_percent.append(_or_nan(exposure.commanded_power_percent))
        self.frame_camera_indices.append(exposure.camera_index)
        self.frame_wavelength_sources.append(exposure.wavelength_source)
        self.frame_camera_timestamps_ns.append(
            -1 if packet.camera_timestamp_ns is None else packet.camera_timestamp_ns
        )
        self.frame_host_received_s.append(packet.host_received_s)
        self.frame_values.append(sample.values)
        self.frame_saturation_fractions.append(sample.saturation_fractions)
        self.frame_saved_indices.append(saved_index)
