"""In-memory stores with expiry and size limits.

Everything here is lost on restart and is per-process. Phase 2 replaces these with
Postgres (sessions) and Redis (dedup + locks) behind the same small interfaces.
"""
import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field

Content = dict  # one Gemini `contents` entry: {'role': ..., 'parts': [...]}


@dataclass
class Session:
    # Each turn is the full exchange started by one user text message:
    # [user text, model (maybe functionCall), user functionResponse, ..., model final text].
    # Trimming whole turns never separates a function call from its response.
    turns: list[list[Content]] = field(default_factory=list)
    turn_count: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used: float = field(default_factory=time.monotonic)

    def history(self) -> list[Content]:
        return [content for turn in self.turns for content in turn]


class SessionStore:
    def __init__(self, ttl_seconds: float, max_sessions: int):
        self.ttl = ttl_seconds
        self.max_sessions = max_sessions
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    def get(self, session_id: str) -> Session:
        now = time.monotonic()
        self._evict(now)
        session = self._sessions.get(session_id)
        if session is None:
            session = self._sessions[session_id] = Session()
        self._sessions.move_to_end(session_id)
        session.last_used = now
        return session

    def _evict(self, now: float) -> None:
        # Oldest-first; never drop a session that is mid-conversation (lock held).
        for sid in list(self._sessions):
            s = self._sessions[sid]
            expired = now - s.last_used > self.ttl
            over = len(self._sessions) > self.max_sessions
            if not (expired or over):
                break
            if not s.lock.locked():
                del self._sessions[sid]

    def clear(self) -> None:
        self._sessions.clear()


class MessageLedger:
    """Tracks inbound WhatsApp message ids so Meta retries never cause double replies.

    States: 'processing' (claimed, in flight), 'answered' (reply generated but not yet
    delivered; a retry re-sends the stored reply instead of asking the model again), 'done'.
    """

    def __init__(self, ttl_seconds: float):
        self.ttl = ttl_seconds
        self._entries: OrderedDict[str, tuple[str, str | None, float]] = OrderedDict()

    def _evict(self, now: float) -> None:
        while self._entries:
            _, (_, _, ts) = next(iter(self._entries.items()))
            if now - ts <= self.ttl:
                break
            self._entries.popitem(last=False)

    def claim(self, message_id: str) -> tuple[bool, str | None]:
        """Returns (should_process, stored_answer). Claiming is atomic within the event loop."""
        now = time.monotonic()
        self._evict(now)
        entry = self._entries.get(message_id)
        if entry is not None:
            state, answer, _ = entry
            if state != 'answered':
                return False, None
            self._entries[message_id] = ('processing', answer, now)
            return True, answer
        self._entries[message_id] = ('processing', None, now)
        return True, None

    def mark_answered(self, message_id: str, answer: str) -> None:
        self._set(message_id, 'answered', answer)

    def mark_done(self, message_id: str) -> None:
        self._set(message_id, 'done', None)

    def release(self, message_id: str) -> None:
        """Processing failed: keep a generated answer for the retry, otherwise forget the claim."""
        entry = self._entries.get(message_id)
        if entry is None:
            return
        _, answer, _ = entry
        if answer is None:
            del self._entries[message_id]
        else:
            self._set(message_id, 'answered', answer)

    def _set(self, message_id: str, state: str, answer: str | None) -> None:
        self._entries[message_id] = (state, answer, time.monotonic())
        self._entries.move_to_end(message_id)

    def clear(self) -> None:
        self._entries.clear()
