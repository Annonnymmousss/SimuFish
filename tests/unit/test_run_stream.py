"""SSE cursor isolation, frame escaping and bounded bus subscriptions."""

import asyncio
import json
from uuid import uuid4

import pytest
from app.domain.stream import StreamRecord, cursor_for
from app.infra.event_bus import RunEventBus


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1",
        "foreign:1",
        ":1",
        "{run}:0",
        "{run}:-1",
        "{run}:01",
        "{run}:1\nid:2",
        "{run}:\u0661",
        "{run}:9223372036854775808",
    ],
)
def test_invalid_cursor(value):
    run = uuid4()
    with pytest.raises(ValueError):
        cursor_for(run, value.replace("{run}", str(run)))


def test_cursor_is_run_scoped_and_frames_escape_payload():
    run = uuid4()
    assert cursor_for(run, None) == 0
    assert cursor_for(run, f"{run}:9") == 9
    with pytest.raises(ValueError):
        cursor_for(uuid4(), f"{run}:9")
    record = StreamRecord(
        run_id=run,
        sequence=9,
        key="event:x",
        kind="event",
        round_number=1,
        data={"text": "hello\n\nevent: run_done\nid: 999\r"},
    )
    lines = record.frame().splitlines()
    assert lines[0] == f"id: {run}:9" and lines[1] == "event: event"
    assert len(lines) == 4
    assert json.loads(lines[2].removeprefix("data: "))["data"] == record.data


async def test_bus_coalesces_without_tasks_and_cleans_up_on_error():
    bus, run = RunEventBus(), uuid4()
    baseline = asyncio.all_tasks()
    with bus.subscribe(run) as first, bus.subscribe(run) as second:
        assert bus.subscriber_count == 2
        for _ in range(10000):
            bus.notify(run)
        assert first.is_set() and second.is_set()
        first.clear()
        bus.notify(uuid4())
        assert not first.is_set()
        with pytest.raises(RuntimeError), bus.subscribe(run):
            raise RuntimeError("disconnect")
        assert bus.subscriber_count == 2
        bus.close()
        assert first.is_set() and second.is_set()
    assert bus.subscriber_count == 0 and not bus._subscribers
    assert asyncio.all_tasks() == baseline
    with bus.subscribe(run) as closed:
        assert closed.is_set() and bus.subscriber_count == 0
