"""A slider and the typed-value box beside it, kept showing the same value."""

from __future__ import annotations

import weakref

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QDoubleSpinBox, QSlider


class SliderEntryLink(QObject):
    """Keeps an integer slider and the spin box showing its value in step.

    ``steps_per_unit`` slider steps make one unit of the spin box (10 for 0.1 dB or 0.1 %,
    100 for 0.01 V). Signals connect to QObject methods, never to lambdas or partials,
    which macOS with Python 3.13.16 and PySide6 6.8.3 dropped; see ``slots``.
    """

    def __init__(self, slider: QSlider, spin: QDoubleSpinBox, steps_per_unit: int = 10) -> None:
        super().__init__(spin)
        # Weak: a strong reference to its own parent would form a collectable cycle.
        self._slider = weakref.ref(slider)
        self._spin = weakref.ref(spin)
        self._steps_per_unit = steps_per_unit
        slider.valueChanged.connect(self.slider_moved)
        spin.valueChanged.connect(self.spin_changed)

    def slider_moved(self, steps: int) -> None:
        spin = self._spin()
        if spin is not None:
            spin.setValue(steps / self._steps_per_unit)

    def spin_changed(self, value: float) -> None:
        slider = self._slider()
        if slider is not None:
            slider.setValue(round(value * self._steps_per_unit))
