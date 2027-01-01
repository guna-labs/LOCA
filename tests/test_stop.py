"""Unit tests for the cooperative stop control mechanism."""

import threading
import time
import pytest

from loca.safety.stop import Cancelled, StopFlag


def test_fresh_flag_is_not_set():
    flag = StopFlag()
    assert not flag.is_set()
    # check() does nothing
    flag.check()


def test_request_stop_sets_flag():
    flag = StopFlag()
    flag.request_stop()
    assert flag.is_set()
    with pytest.raises(Cancelled):
        flag.check()


def test_reset_clears_flag():
    flag = StopFlag()
    flag.request_stop()
    assert flag.is_set()
    flag.reset()
    assert not flag.is_set()
    flag.check()  # Does not raise


def test_thread_safety_cancellation():
    flag = StopFlag()
    cancelled_event = threading.Event()

    def worker():
        try:
            for _ in range(100):
                flag.check()
                time.sleep(0.01)
        except Cancelled:
            cancelled_event.set()

    t = threading.Thread(target=worker, daemon=True)
    t.start()

    time.sleep(0.03)
    flag.request_stop()
    t.join(timeout=1.0)

    assert not t.is_alive()
    assert cancelled_event.is_set()

