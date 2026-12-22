import time
from contextlib import contextmanager
from threading import Event, Thread

import pytest

from src.api import tool_run_queue
from src.api.tool_run_queue import CallerLeftQueue, ToolRunQueue, WaitedTooLong

EVENTUALLY_SECONDS = 60


def eventually(condition) -> bool:
    deadline = time.monotonic() + EVENTUALLY_SECONDS
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def waiting_runs(queue: ToolRunQueue) -> int:
    return sum(len(runs) for runs in list(queue._waiting.values()))


class QueuedRuns:
    def __init__(self, queue: ToolRunQueue):
        self.queue = queue
        self.started = []
        self.threads = []

    def add(self, caller: str, run: str, may_finish: Event | None = None) -> None:
        def take_a_turn():
            with self.queue.turn(caller, Event()):
                self.started.append(run)
                if may_finish is not None:
                    may_finish.wait(EVENTUALLY_SECONDS)

        already_waiting = waiting_runs(self.queue)
        thread = Thread(target=take_a_turn)
        thread.start()
        self.threads.append(thread)
        # one at a time, so the arrival order is the order of these calls
        assert eventually(
            lambda: run in self.started or waiting_runs(self.queue) > already_waiting
        )

    def join(self) -> None:
        for thread in self.threads:
            thread.join(EVENTUALLY_SECONDS)


@contextmanager
def slot_held(queue: ToolRunQueue, caller: str = "someone"):
    with queue.turn(caller, Event()):
        yield


def test_one_callers_runs_start_in_the_order_they_arrived():
    queue = ToolRunQueue(lambda: 1)
    runs = QueuedRuns(queue)
    with slot_held(queue):
        for number in range(4):
            runs.add("alice", f"alice {number}")
    runs.join()

    assert runs.started == ["alice 0", "alice 1", "alice 2", "alice 3"]


def test_callers_take_turns_however_many_runs_one_of_them_queued():
    queue = ToolRunQueue(lambda: 1)
    runs = QueuedRuns(queue)
    with slot_held(queue):
        for number in range(4):
            runs.add("alice", f"alice {number}")
        runs.add("bob", "bob 0")
        runs.add("carol", "carol 0")
        runs.add("bob", "bob 1")
    runs.join()

    assert runs.started == [
        "alice 0", "bob 0", "carol 0", "alice 1", "bob 1", "alice 2", "alice 3",
    ]


def test_a_free_slot_goes_to_the_caller_with_fewer_runs_going():
    queue = ToolRunQueue(lambda: 2)
    runs = QueuedRuns(queue)
    alice_may_finish = Event()
    runs.add("alice", "alice 0", alice_may_finish)
    with slot_held(queue):
        runs.add("alice", "alice 1")
        runs.add("bob", "bob 0")
    assert eventually(lambda: len(runs.started) == 3)
    alice_may_finish.set()
    runs.join()

    assert runs.started == ["alice 0", "bob 0", "alice 1"]


def test_no_more_runs_than_the_limit_are_going_at_once():
    queue = ToolRunQueue(lambda: 2)
    runs = QueuedRuns(queue)
    may_finish = Event()
    for number in range(4):
        runs.add(f"caller {number}", f"run {number}", may_finish)

    assert runs.started == ["run 0", "run 1"]
    may_finish.set()
    runs.join()
    assert len(runs.started) == 4


def test_a_disconnected_caller_leaves_the_queue_to_the_next_one():
    queue = ToolRunQueue(lambda: 1)
    runs = QueuedRuns(queue)
    disconnected = Event()
    left = []

    def wait_and_leave():
        with pytest.raises(CallerLeftQueue):
            with queue.turn("alice", disconnected):
                pass
        left.append(True)

    with slot_held(queue):
        alice = Thread(target=wait_and_leave)
        alice.start()
        assert eventually(lambda: waiting_runs(queue) == 1)
        runs.add("bob", "bob 0")
        disconnected.set()
        # the slot is still taken here
        assert eventually(lambda: left)
        assert list(queue._waiting) == ["bob"]
    runs.join()
    alice.join(EVENTUALLY_SECONDS)

    assert runs.started == ["bob 0"]


def test_a_run_that_waited_too_long_is_refused_and_leaves_the_queue(monkeypatch):
    monkeypatch.setattr(tool_run_queue, "MAXIMUM_WAIT_SECONDS", 0.2)
    queue = ToolRunQueue(lambda: 1)

    with slot_held(queue):
        with pytest.raises(WaitedTooLong):
            with queue.turn("alice", Event()):
                pass
        assert not queue._waiting
    with queue.turn("alice", Event()):
        pass


def test_a_run_that_raises_gives_its_slot_back():
    queue = ToolRunQueue(lambda: 1)

    with pytest.raises(ValueError):
        with queue.turn("alice", Event()):
            raise ValueError
    with queue.turn("bob", Event()):
        pass

    assert not queue._running
