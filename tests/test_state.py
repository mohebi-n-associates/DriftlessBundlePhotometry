import pytest

from driftless_photometry.state import AcquisitionState, AcquisitionStateMachine


def test_happy_path_state_transitions() -> None:
    state = AcquisitionStateMachine()
    for target in (
        AcquisitionState.READY,
        AcquisitionState.CALIBRATING,
        AcquisitionState.ARMED,
        AcquisitionState.RECORDING,
        AcquisitionState.DRAINING,
        AcquisitionState.READY,
    ):
        state.transition(target)
    assert state.state is AcquisitionState.READY


def test_invalid_transition_is_rejected() -> None:
    state = AcquisitionStateMachine()
    with pytest.raises(RuntimeError, match="invalid acquisition transition"):
        state.transition(AcquisitionState.RECORDING)


ALLOWED = {
    AcquisitionState.DISCONNECTED: {AcquisitionState.READY, AcquisitionState.ERROR},
    AcquisitionState.READY: {
        AcquisitionState.DISCONNECTED,
        AcquisitionState.CALIBRATING,
        AcquisitionState.ARMED,
        AcquisitionState.ERROR,
    },
    AcquisitionState.CALIBRATING: {
        AcquisitionState.READY,
        AcquisitionState.ARMED,
        AcquisitionState.ERROR,
    },
    AcquisitionState.ARMED: {
        AcquisitionState.READY,
        AcquisitionState.RECORDING,
        AcquisitionState.ERROR,
    },
    AcquisitionState.RECORDING: {AcquisitionState.DRAINING, AcquisitionState.ERROR},
    AcquisitionState.DRAINING: {AcquisitionState.READY, AcquisitionState.ERROR},
    AcquisitionState.ERROR: {AcquisitionState.DISCONNECTED, AcquisitionState.READY},
}
PATH_TO = {
    AcquisitionState.DISCONNECTED: (),
    AcquisitionState.READY: (AcquisitionState.READY,),
    AcquisitionState.CALIBRATING: (AcquisitionState.READY, AcquisitionState.CALIBRATING),
    AcquisitionState.ARMED: (AcquisitionState.READY, AcquisitionState.ARMED),
    AcquisitionState.RECORDING: (
        AcquisitionState.READY,
        AcquisitionState.ARMED,
        AcquisitionState.RECORDING,
    ),
    AcquisitionState.DRAINING: (
        AcquisitionState.READY,
        AcquisitionState.ARMED,
        AcquisitionState.RECORDING,
        AcquisitionState.DRAINING,
    ),
    AcquisitionState.ERROR: (AcquisitionState.ERROR,),
}


@pytest.mark.parametrize("source", list(AcquisitionState))
@pytest.mark.parametrize("target", list(AcquisitionState))
def test_every_transition_is_allowed_or_raises(
    source: AcquisitionState, target: AcquisitionState
) -> None:
    state = AcquisitionStateMachine()
    for step in PATH_TO[source]:
        state.transition(step)
    assert state.state is source
    if target in ALLOWED[source]:
        state.transition(target)
        assert state.state is target
    else:  # self-transitions included: a double start must not pass silently
        with pytest.raises(RuntimeError, match="invalid acquisition transition"):
            state.transition(target)
        assert state.state is source


def test_error_is_reachable_from_every_active_state() -> None:
    for source in set(AcquisitionState) - {AcquisitionState.ERROR}:
        assert AcquisitionState.ERROR in ALLOWED[source]
