"""
PostgreSQL LISTEN/NOTIFY realtime manager + SSE helper.

How it works:
  1. RealtimeManager opens a raw asyncpg connection (separate from SQLAlchemy pool).
  2. It calls LISTEN on a channel name, e.g. "app_one_updates".
  3. sse_generator() gives each client its own queue and yields SSE-formatted strings.
  4. FastAPI's StreamingResponse streams those strings to the browser.

How to send notifications from PostgreSQL:
  -- Ad-hoc from psql:
  NOTIFY app_one_updates, '{"id": 1, "action": "created"}';

  -- From a trigger (fire on INSERT):
  CREATE OR REPLACE FUNCTION notify_app_one() RETURNS trigger AS $$
  BEGIN
    PERFORM pg_notify('app_one_updates', row_to_json(NEW)::text);
    RETURN NEW;
  END;
  $$ LANGUAGE plpgsql;

  CREATE TRIGGER app_one_insert_notify
    AFTER INSERT ON items
    FOR EACH ROW EXECUTE FUNCTION notify_app_one();

Topics (optional):
  A client that passes a topic only receives JSON payloads that list it:
  {"topics": ["session:abc"], ...}
"""

import asyncio
import json
import logging

import asyncpg

from core.config import settings

logger = logging.getLogger(__name__)

# A client this far behind is disconnected, so it cannot grow memory forever
MAX_QUEUED_EVENTS = 1000
PING_SECONDS = 30
MAX_RETRY_SECONDS = 30


class RealtimeManager:
    """
    Manages a single asyncpg connection per channel for LISTEN/NOTIFY.
    Call listen() during app startup and unlisten() on shutdown.
    """

    def __init__(self) -> None:
        # Maps channel name -> asyncpg Connection
        self._connections: dict[str, asyncpg.Connection] = {}
        # Maps channel name -> one asyncio.Queue of incoming payloads per connected client
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        # Maps channel name -> the task that reconnects a dropped connection
        self._tasks: dict[str, asyncio.Task] = {}

    async def listen(self, channel: str) -> None:
        """Open a dedicated asyncpg connection and start listening on `channel`."""
        lost = await self._connect(channel)
        self._subscribers.setdefault(channel, set())
        self._tasks[channel] = asyncio.create_task(self._keep_listening(channel, lost))

    async def unlisten(self, channel: str) -> None:
        """Stop listening and close the connection for `channel`."""
        task = self._tasks.pop(channel, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        conn = self._connections.pop(channel, None)
        if conn:
            await conn.close()
        self._end_streams(channel)
        self._subscribers.pop(channel, None)

    async def _connect(self, channel: str) -> asyncio.Event:
        """Connect and LISTEN. The returned event is set when the connection closes."""
        # asyncpg uses the raw postgres:// DSN, not the sqlalchemy+asyncpg:// one
        # asyncpg needs postgresql://, strip +asyncpg if present (handles both Railway and local URLs)
        raw_dsn = settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
        conn = await asyncpg.connect(raw_dsn)
        lost = asyncio.Event()

        def _on_notify(conn, pid, channel, payload):
            # Called by asyncpg on each NOTIFY; enqueue the payload for SSE consumers
            for queue in list(self._subscribers.get(channel, ())):
                if queue.full():
                    self._end_stream(channel, queue)
                else:
                    queue.put_nowait(payload)

        conn.add_termination_listener(lambda _: lost.set())
        await conn.add_listener(channel, _on_notify)
        self._connections[channel] = conn
        return lost

    async def _keep_listening(self, channel: str, lost: asyncio.Event) -> None:
        while True:
            try:
                await asyncio.wait_for(lost.wait(), timeout=PING_SECONDS)
            except asyncio.TimeoutError:
                # A connection can die without closing, so ask it something
                try:
                    await self._connections[channel].execute("SELECT 1", timeout=10)
                    continue
                except Exception:
                    logger.warning("Realtime ping failed on %s", channel)

            logger.warning("Realtime connection lost on %s, reconnecting", channel)
            self._connections.pop(channel).terminate()
            delay = 1
            while True:
                try:
                    lost = await self._connect(channel)
                    break
                except Exception:
                    logger.warning("Realtime reconnect failed on %s, retrying in %ss", channel, delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, MAX_RETRY_SECONDS)

            # Events sent during the outage are gone. Ending the streams makes browsers reconnect and refetch
            self._end_streams(channel)

    def _end_stream(self, channel: str, queue: asyncio.Queue) -> None:
        self._subscribers[channel].discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def _end_streams(self, channel: str) -> None:
        for queue in list(self._subscribers.get(channel, ())):
            self._end_stream(channel, queue)

    @staticmethod
    def _has_topic(payload: str, topic: str) -> bool:
        try:
            data = json.loads(payload)
        except ValueError:
            return False
        topics = data.get("topics") if isinstance(data, dict) else None
        return isinstance(topics, list) and topic in topics

    async def sse_generator(self, channel: str, topic: str | None = None):
        """
        Async generator that yields SSE-formatted strings for a given channel.
        Mount this as a StreamingResponse in your route handler.

        SSE wire format:
            data: <payload>\n\n
        """
        if channel not in self._tasks:
            # Channel not registered — send one error event then stop
            yield f"event: error\ndata: channel '{channel}' is not active\n\n"
            return

        queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_QUEUED_EVENTS)
        self._subscribers[channel].add(queue)
        try:
            # Send an initial connection event so the browser knows it's live
            yield f"event: connected\ndata: listening on {channel}\n\n"

            while True:
                # Wait for the next notification (poll every second to stay alive)
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    # Heartbeat comment to keep the connection open through proxies
                    yield ": heartbeat\n\n"
                    continue
                if payload is None:
                    return
                if topic is None or self._has_topic(payload, topic):
                    yield f"data: {payload}\n\n"
        finally:
            self._subscribers.get(channel, set()).discard(queue)


# Module-level singleton — imported by main.py and route handlers
realtime = RealtimeManager()
