"""Regression tests for the extracted FaceTech crossing algorithm."""

import pytest


from vision.line_counter import LineCrossingCounter  # noqa: E402


def positions(counter, values, identity=1, start=0):
    events = []
    for i, value in enumerate(values):
        point = (value, 0.8) if counter.axis == "x" else (0.5, value)
        events.extend(counter.update([(identity, *point)], now=start+i*0.1))
    return events

def test_forward_return_and_multiple_passages():
    counter = LineCrossingCounter()
    events = positions(counter, [0.2,0.2,0.4,0.5,0.7,0.7,0.8,0.7,0.4,0.3,0.2,0.7,0.8])
    assert [e["direction"] for e in events] == ["left_to_right", "right_to_left", "left_to_right"]

def test_no_global_cooldown_for_a_crowd():
    counter = LineCrossingCounter()
    events = []
    for frame, x in enumerate([0.2,0.2,0.3,0.7,0.7]):
        events += counter.update([(i,x,0.8) for i in range(12)], now=frame*0.05)
    assert len(events) == 12
    assert len({e["event_id"] for e in events}) == 12

def test_both_directions_same_frame():
    counter = LineCrossingCounter()
    events = []
    for frame, x in enumerate([0.2,0.2,0.3,0.7,0.7]):
        events += counter.update([(1,x,0.8),(2,1-x,0.8)], now=frame*0.1)
    assert sorted(e["direction"] for e in events) == ["left_to_right","right_to_left"]

def test_deadband_jitter_does_not_count():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.48,0.51,0.49,0.53,0.47,0.52,0.2,0.2])

def test_single_noisy_detection_is_not_a_crossing():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.8,0.2,0.2,0.8,0.2])

def test_disappeared_track_is_not_extrapolated():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.42])
    assert counter.update([], now=1) == []
    assert counter.update([], now=2) == []

def test_short_occlusion_same_identity_can_continue():
    counter = LineCrossingCounter()
    positions(counter, [0.2,0.2,0.3])
    counter.update([], now=1)
    events = positions(counter, [0.7,0.7], start=1.1)
    assert len(events) == 1

def test_expired_identity_does_not_bridge_a_long_gap():
    counter = LineCrossingCounter(max_idle=2)
    positions(counter, [0.2,0.2,0.3])
    assert not positions(counter, [0.7,0.7], start=8)

def test_skipped_middle_frames_still_allow_observed_crossing():
    assert len(positions(LineCrossingCounter(), [0.2,0.2,0.8,0.8])) == 1

def test_roi_excludes_people_outside_door():
    counter = LineCrossingCounter(roi=(0.3,0.7))
    assert not positions(counter, [0.2,0.2,0.8,0.8])
    assert len(counter.tracks) == 0

def test_roi_exit_clears_armed_state():
    counter = LineCrossingCounter(roi=(0.3,0.9))
    positions(counter, [0.2,0.2])
    counter.update([(1,0.5,0.1)], now=0.3)
    assert not positions(counter, [0.8,0.8], start=0.4)

def test_horizontal_crossing():
    events = positions(LineCrossingCounter(axis="y"), [0.2,0.2,0.8,0.8])
    assert len(events) == 1

@pytest.mark.parametrize("cfg", [
    {"axis":"z"}, {"position":float("nan")}, {"band":0},
    {"roi":(0.8,0.2)}, {"position":0.1,"band":0.15},
])
def test_invalid_counter_settings(cfg):
    with pytest.raises(ValueError):
        LineCrossingCounter(**cfg)
