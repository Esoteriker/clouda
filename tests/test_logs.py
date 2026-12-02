"""The job log pipeline: RabbitMQ message -> registry -> SSE stream."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.schemas.log import GelfLogEntry, TerminateMessage
from app.services.log_ingest import extract_job_id_from_routing_key
from app.services.log_registry import CLOSE, DONE, JobLogRegistry
from app.services.log_stream import LogStreamService, format_event, parse_last_event_id
from app.services.rabbit_consumer import RabbitLogConsumer
from tests.conftest import Ctx, api, make_settings, running_app


def entry(message: str = "m", **kwargs) -> GelfLogEntry:
    return GelfLogEntry(message=message, **kwargs)


def parse_frame(frame: str) -> dict:
    """``"id:1\\nevent:log\\ndata:{...}\\n\\n"`` -> ``{"id": "1", "event": "log", "data": {...}}``"""
    assert frame.endswith("\n\n"), repr(frame)
    fields = dict(line.split(":", 1) for line in frame[:-2].split("\n"))
    if "data" in fields:
        fields["data"] = json.loads(fields["data"])
    return fields


# ---------------------------------------------------------------------------------------- registry
def test_sequence_numbers_increase_per_job():
    registry = JobLogRegistry()
    assert registry.append("job", entry()) == -1  # unknown job: nothing is buffered
    registry.start_if_absent("job")
    registry.start_if_absent("other")
    assert [registry.append("job", entry(str(i))) for i in range(3)] == [1, 2, 3]
    assert registry.append("other", entry()) == 1  # independent counter
    registry.start_if_absent("job")  # idempotent: does not reset anything
    assert registry.append("job", entry()) == 4


def test_snapshot_since_returns_only_newer_lines():
    registry = JobLogRegistry()
    registry.start_if_absent("job")
    for i in range(1, 6):
        registry.append("job", entry(f"line {i}"))

    assert [r.seq for r in registry.snapshot_since("job", 0)] == [1, 2, 3, 4, 5]
    assert [r.message for r in registry.snapshot_since("job", 3)] == ["line 4", "line 5"]
    assert registry.snapshot_since("job", 5) == []
    assert registry.snapshot_since("job", 999) == []
    assert registry.snapshot_since("job", -7) == registry.snapshot_since("job", 0)
    assert registry.snapshot_since("unknown", 0) == []


def test_only_the_newest_lines_are_kept():
    registry = JobLogRegistry(max_per_job=3)
    registry.start_if_absent("job")
    for i in range(1, 6):
        registry.append("job", entry(f"line {i}"))

    assert [r.seq for r in registry.snapshot_since("job", 0)] == [3, 4, 5]  # 1 and 2 were dropped
    assert [r.seq for r in registry.snapshot_since("job", 3)] == [4, 5]  # resuming still lines up
    assert [r.seq for r in registry.snapshot_since("job", 1)] == [3, 4, 5]
    assert registry.append("job", entry()) == 6  # numbering carries on


def test_payload_prefers_at_timestamp_and_exposes_terminate_info():
    registry = JobLogRegistry()
    registry.start_if_absent("job")
    registry.append("job", entry("plain", created="c-time"))
    registry.append("job", entry("stamped", created="c-time", at_timestamp="at-time"))
    registry.append(
        "job", entry("bye", terminate_message=TerminateMessage(exit_state=1, elapsed_time=42, num_log_entries=9))
    )
    plain, stamped, bye = registry.snapshot_since("job", 0)

    assert plain.to_payload() == {
        "seq": 1,
        "simplifiedLogEntryInfo": {
            "created": "c-time", "message": "plain",
            "terminateExitState": None, "terminateElapsedTime": None, "terminateNumLogEntries": None,
        },
    }
    assert stamped.to_payload()["simplifiedLogEntryInfo"]["created"] == "at-time"
    info = bye.to_payload()["simplifiedLogEntryInfo"]
    assert (info["terminateExitState"], info["terminateElapsedTime"], info["terminateNumLogEntries"]) == (1, 42, 9)


def test_remove_job_state_forgets_the_job_and_closes_its_streams():
    registry = JobLogRegistry()
    registry.start_if_absent("job")
    registry.append("job", entry())
    registry.complete("job")
    subscription = registry.subscribe("job")

    registry.remove_job_state("job")

    assert subscription.queue.get_nowait() is CLOSE
    assert registry.append("job", entry()) == -1
    assert registry.snapshot_since("job", 0) == []
    assert registry.is_completed("job") is False
    assert registry.subscriber_count("job") == 0


def test_subscribers_receive_new_lines_and_done_until_they_unsubscribe():
    registry = JobLogRegistry()
    registry.start_if_absent("job")
    first, second = registry.subscribe("job"), registry.subscribe("job")

    registry.append("job", entry("hello"))
    assert first.queue.get_nowait().message == "hello" and second.queue.get_nowait().message == "hello"

    registry.unsubscribe("job", second)
    registry.complete("job")
    assert first.queue.get_nowait() is DONE
    assert second.queue.empty()
    assert registry.is_completed("job") is True


def test_a_subscriber_that_cannot_keep_up_is_cut_off():
    registry = JobLogRegistry(subscriber_queue_size=2)
    registry.start_if_absent("job")
    slow = registry.subscribe("job")
    for i in range(3):
        registry.append("job", entry(str(i)))

    # the backlog was dropped in favour of an end-of-stream marker; the client resumes via Last-Event-ID
    assert slow.queue.qsize() == 1 and slow.queue.get_nowait() is CLOSE
    assert [r.seq for r in registry.snapshot_since("job", 0)] == [1, 2, 3]  # nothing was lost from the buffer


# ---------------------------------------------------------------------------------------- stream
def test_last_event_id_parsing():
    assert [parse_last_event_id(v) for v in (None, "", "  ", "12", "abc", "1.5")] == [0, 0, 0, 12, 0, 0]


def test_event_format():
    assert format_event("done", "true") == "event:done\ndata:true\n\n"
    assert format_event("log", "{}", 7) == "id:7\nevent:log\ndata:{}\n\n"


@pytest.fixture
def stream_setup():
    registry = JobLogRegistry()
    return registry, LogStreamService(registry)


async def test_stream_replays_after_last_event_id_then_follows_live(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")
    for i in range(1, 4):
        registry.append("job", entry(f"line {i}"))

    stream = service.stream("job", "1", 5)
    replayed = [parse_frame(await asyncio.wait_for(stream.__anext__(), 1)) for _ in range(2)]
    assert [(f["id"], f["event"], f["data"]["simplifiedLogEntryInfo"]["message"]) for f in replayed] == [
        ("2", "log", "line 2"), ("3", "log", "line 3"),
    ]
    assert replayed[0]["data"]["seq"] == 2

    waiting = asyncio.ensure_future(stream.__anext__())
    done, _ = await asyncio.wait({waiting}, timeout=0.2)
    assert not done  # caught up: the stream now waits for new lines
    registry.append("job", entry("line 4"))
    live = parse_frame(await asyncio.wait_for(waiting, 1))
    assert (live["id"], live["data"]["simplifiedLogEntryInfo"]["message"]) == ("4", "line 4")

    await stream.aclose()
    assert registry.subscriber_count("job") == 0  # disconnecting cleans up


async def test_stream_without_last_event_id_replays_everything(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")
    registry.append("job", entry("a"))
    registry.append("job", entry("b"))
    for header in (None, "", "garbage"):
        stream = service.stream("job", header, 5)
        frames = [parse_frame(await asyncio.wait_for(stream.__anext__(), 1)) for _ in range(2)]
        assert [f["id"] for f in frames] == ["1", "2"]
        await stream.aclose()


async def test_opening_a_stream_for_an_unknown_job_starts_buffering_it(stream_setup):
    registry, service = stream_setup
    stream = service.stream("fresh", None, 5)
    waiting = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0.05)  # let the generator subscribe
    assert registry.append("fresh", entry("first")) == 1
    assert parse_frame(await asyncio.wait_for(waiting, 1))["data"]["simplifiedLogEntryInfo"]["message"] == "first"
    await stream.aclose()


async def test_connected_clients_get_done_and_the_connection_stays_open(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")
    stream = service.stream("job", None, 5)

    waiting = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0.05)
    registry.complete("job")
    assert parse_frame(await asyncio.wait_for(waiting, 1)) == {"event": "done", "data": True}

    # like the Spring app (and what the frontend's EventSource relies on), the connection is NOT closed
    after = asyncio.ensure_future(stream.__anext__())
    done, _ = await asyncio.wait({after}, timeout=0.2)
    assert not done
    after.cancel()
    await asyncio.gather(after, return_exceptions=True)


async def test_late_clients_get_the_backlog_then_done_and_the_connection_stays_open(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")
    registry.append("job", entry("only line"))
    registry.complete("job")

    stream = service.stream("job", None, 5)
    assert parse_frame(await asyncio.wait_for(stream.__anext__(), 1))["event"] == "log"
    assert parse_frame(await asyncio.wait_for(stream.__anext__(), 1)) == {"event": "done", "data": True}
    after = asyncio.ensure_future(stream.__anext__())
    done, _ = await asyncio.wait({after}, timeout=0.2)
    assert not done
    after.cancel()
    await asyncio.gather(after, return_exceptions=True)


async def test_stream_ends_on_timeout_and_when_the_job_is_deleted(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")

    timed_out = [frame async for frame in service.stream("job", None, 0.1)]
    assert timed_out == []
    assert registry.subscriber_count("job") == 0

    stream = service.stream("job", None, 5)
    waiting = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0.05)
    registry.remove_job_state("job")
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(waiting, 1)


async def test_frames_stay_on_one_line_whatever_the_message_contains(stream_setup):
    registry, service = stream_setup
    registry.start_if_absent("job")
    nasty = "line1\nline2\r\nüñíçødé   \"quoted\""
    registry.append("job", entry(nasty))

    stream = service.stream("job", None, 5)
    raw = await asyncio.wait_for(stream.__anext__(), 1)
    await stream.aclose()
    assert raw.count("\n") == 4  # id, event, data lines + the blank line: no newline leaked out of the message
    assert "üñíçødé" in raw  # UTF-8 as is, not \u-escaped
    assert parse_frame(raw)["data"]["simplifiedLogEntryInfo"]["message"] == nasty


async def test_sse_endpoint_headers_and_resume(tmp_path):
    async with running_app(tmp_path, sse_timeout_seconds=1) as ctx:
        registry = ctx.services.log_registry
        registry.start_if_absent("job-1")
        for i in range(1, 4):
            registry.append("job-1", entry(f"line {i}"))

        anon = await ctx.new_client()  # the log stream needs no authentication
        response = await anon.get(api("/api/jobs/job-1/logs/stream"), headers={"Last-Event-ID": "1"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    frames = [parse_frame(f + "\n\n") for f in response.text.strip().split("\n\n")]
    assert [(f["id"], f["data"]["simplifiedLogEntryInfo"]["message"]) for f in frames] == [
        ("2", "line 2"), ("3", "line 3"),
    ]


# ---------------------------------------------------------------------------------------- ingestion
def test_job_id_from_routing_key():
    assert extract_job_id_from_routing_key("logs.jobs.abc-123") == "abc-123"
    assert extract_job_id_from_routing_key("  logs.jobs.abc  ") == "abc"
    assert extract_job_id_from_routing_key("logs.jobs.a.b") == "a.b"
    for bad in (None, "", "   ", "logs.jobs.", "logs.other.abc", "abc"):
        assert extract_job_id_from_routing_key(bad) is None


async def test_the_tag_is_the_job_id(ctx: Ctx):
    ingest = ctx.services.log_ingest
    await ingest.on_log(entry("hello", tag="job-1"), "logs.jobs.something-else")
    registry = ctx.services.log_registry
    assert [r.message for r in registry.snapshot_since("job-1", 0)] == ["hello"]
    assert registry.snapshot_since("something-else", 0) == []  # the tag wins over the routing key


async def test_the_routing_key_is_used_when_there_is_no_tag(ctx: Ctx):
    registry = ctx.services.log_registry
    for tag in (None, "", "   "):
        await ctx.services.log_ingest.on_log(entry("x", tag=tag), "logs.jobs.job-2")
    assert len(registry.snapshot_since("job-2", 0)) == 3


async def test_messages_without_any_job_id_are_dropped(ctx: Ctx):
    registry = ctx.services.log_registry
    await ctx.services.log_ingest.on_log(entry("lost"), None)
    await ctx.services.log_ingest.on_log(entry("lost"), "unrelated.key")
    await ctx.services.log_ingest.on_log(entry("lost", tag="Exit"), "unrelated.key")
    assert registry.append("anything", entry()) == -1  # no job state was created behind our back


async def test_exit_message_finishes_the_job_and_tells_connected_clients(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id)
    registry = admin.services.log_registry
    await admin.services.log_ingest.on_log(entry("working...", tag=job_id), "logs.jobs." + job_id)
    watcher = registry.subscribe(job_id)

    await admin.finish_job(job_id)

    assert watcher.queue.get_nowait() is DONE
    assert registry.is_completed(job_id)
    assert [r.message for r in registry.snapshot_since(job_id, 0)] == ["working..."]  # the exit record is not a log line
    assert (await admin.client.get(api(f"/api/jobs/{job_id}"))).json()["status"] == "TERMINATED"


async def test_exit_without_terminate_info_counts_as_a_failure(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id)
    await admin.services.log_ingest.on_log(GelfLogEntry(tag="Exit"), f"logs.jobs.{job_id}")
    await admin.settle()
    assert (await admin.client.get(api(f"/api/jobs/{job_id}"))).json()["status"] == "FAILED"
    assert (await admin.get_project(project_id))["status"] == "IDLE"


# ---------------------------------------------------------------------------------------- message parsing
def test_gelf_message_parsing_is_lenient_like_the_jackson_mapper():
    parsed = GelfLogEntry.model_validate(
        {
            "version": "1.1", "host": "h1", "short_message": "ignored", "message": "hello",
            "@timestamp": "2025-11-17T14:03:22.123Z", "@version": "1", "level": 6, "tag": "job-1",
            "container_name": "c1", "created": 1700000000.5, "source_host": "10.0.0.1",
            "somethingNew": {"a": 1},
        }
    )
    assert (parsed.message, parsed.tag, parsed.level, parsed.host) == ("hello", "job-1", 6, "h1")
    assert (parsed.at_timestamp, parsed.at_version) == ("2025-11-17T14:03:22.123Z", "1")
    assert parsed.created == "1700000000.5"  # numbers are accepted where text is expected
    assert parsed.terminate_message is None


def test_gelf_defaults_and_terminate_message():
    assert GelfLogEntry.model_validate({"level": None}).level == 0
    assert GelfLogEntry.model_validate({}).level == 0
    assert GelfLogEntry.model_validate({"level": "7"}).level == 7
    parsed = GelfLogEntry.model_validate(
        {"tag": "Exit", "terminateMessage": {"exitState": 1, "elapsedTime": 12, "numLogEntries": 7}}
    )
    assert parsed.terminate_message == TerminateMessage(exit_state=1, elapsed_time=12, num_log_entries=7)


# ---------------------------------------------------------------------------------------- RabbitMQ consumer
class FakeMessage:
    def __init__(self, body: bytes, routing_key: str = "logs.jobs.j1", redelivered: bool = False) -> None:
        self.body = body
        self.routing_key = routing_key
        self.redelivered = redelivered
        self.actions: list = []

    async def ack(self):
        self.actions.append("ack")

    async def nack(self, requeue: bool = True):
        self.actions.append(("nack", requeue))

    async def reject(self, requeue: bool = False):
        self.actions.append(("reject", requeue))


@pytest.fixture
def consumer_factory(tmp_path):
    def build(handler):
        return RabbitLogConsumer(make_settings(tmp_path), handler)

    return build


async def test_consumer_hands_parsed_messages_to_the_handler_and_acks(consumer_factory):
    seen = []

    async def handler(parsed, routing_key):
        seen.append((parsed.message, parsed.tag, routing_key))

    message = FakeMessage(json.dumps({"message": "hi", "tag": "j1"}).encode(), routing_key="logs.jobs.j1")
    await consumer_factory(handler)._process(message)
    assert seen == [("hi", "j1", "logs.jobs.j1")]
    assert message.actions == ["ack"]


@pytest.mark.parametrize("body", [b"not json", b"[1, 2, 3]", b'"just a string"', b"", b'{"level": "high"}'])
async def test_consumer_drops_unparseable_messages_without_requeueing(consumer_factory, body):
    called = False

    async def handler(*_):
        nonlocal called
        called = True

    message = FakeMessage(body)
    await consumer_factory(handler)._process(message)
    assert message.actions == [("reject", False)]
    assert called is False


async def test_dropped_messages_are_logged_without_their_content(consumer_factory, caplog):
    async def handler(*_):
        raise AssertionError("must not be called")

    message = FakeMessage(b'["TOP-SECRET-PAYLOAD"]', routing_key="logs.jobs.j9")
    with caplog.at_level("WARNING"):
        await consumer_factory(handler)._process(message)

    assert message.actions == [("reject", False)]
    assert "Dropping malformed log message (routing key logs.jobs.j9)" in caplog.text
    assert "model_type" in caplog.text  # the reason is logged ...
    assert "TOP-SECRET-PAYLOAD" not in caplog.text  # ... the (possibly large or sensitive) payload is not


async def test_consumer_retries_a_failing_message_exactly_once(consumer_factory):
    async def handler(*_):
        raise RuntimeError("database hiccup")

    consumer = consumer_factory(handler)
    first = FakeMessage(b'{"message": "x"}', redelivered=False)
    await consumer._process(first)
    assert first.actions == [("nack", True)]  # give transient problems a second chance

    second = FakeMessage(b'{"message": "x"}', redelivered=True)
    await consumer._process(second)
    assert second.actions == [("nack", False)]  # but never loop forever on a poison message


async def test_consumer_keeps_going_after_a_failure(consumer_factory):
    outcomes = []

    async def handler(parsed, _):
        if parsed.message == "bad":
            raise RuntimeError("boom")
        outcomes.append(parsed.message)

    consumer = consumer_factory(handler)
    for text in ("one", "bad", "two"):
        await consumer._process(FakeMessage(json.dumps({"message": text}).encode()))
    assert outcomes == ["one", "two"]
