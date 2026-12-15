"""What each open attempt is doing, as its watcher last read it from the stream: the last
interim ``result`` record (the running cost), the last tool the parent called, the parent's
last text (the progress note's source), the parent tool call still in flight and the session's
running background tasks (a session that ended its turn while one runs stays alive and silent
until it finishes: without them a busy task looks stuck). In memory only: a re-attached watcher
replays the stream from offset 0 and so rebuilds its entry (an in-flight call's ``since`` is
then the replay time)."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from src.stream import (
    WORKFLOW_TOOL,
    AssistantText,
    BackgroundTask,
    BackgroundTasks,
    Ev,
    ParentToolResult,
    ParentToolUse,
    Result,
    WorkflowCall,
)


@dataclass(frozen=True)
class InFlight:
    tool_use_id: str
    name: str
    since: float


@dataclass
class AttemptActivity:
    last_result: Result | None = None
    last_tool: str | None = None
    last_text: str | None = None
    last_event_at: float | None = None
    # Parent tool calls without a result yet, by tool_use_id (a turn can issue several).
    in_flight: dict[str, InFlight] = field(default_factory=dict)
    background: tuple[BackgroundTask, ...] = ()

    def oldest_in_flight(self) -> InFlight | None:
        """The longest-running parent call still without a result (None: none in flight)."""
        return min(self.in_flight.values(), key=lambda f: f.since, default=None)


class ActivityBook:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, int], AttemptActivity] = {}

    def update(self, task_id: str, n: int, events: Sequence[Ev], at: float) -> None:
        """Record a poll's ``events`` (read at ``at``). An entry exists from the first poll on,
        events or not: the watcher has then seen the whole stream so far."""
        entry = self._entries.setdefault((task_id, n), AttemptActivity())
        for event in events:
            if isinstance(event, Result):
                entry.last_result = event
            elif isinstance(event, ParentToolUse):
                entry.last_tool = event.name
                entry.in_flight[event.tool_use_id] = InFlight(event.tool_use_id, event.name, at)
            elif isinstance(event, ParentToolResult):
                entry.in_flight.pop(event.tool_use_id, None)
            elif isinstance(event, BackgroundTasks):
                entry.background = tuple(event.tasks)
            elif isinstance(event, WorkflowCall):
                entry.last_tool = WORKFLOW_TOOL
            elif isinstance(event, AssistantText):
                entry.last_text = event.text
        if events:
            entry.last_event_at = at

    def get(self, task_id: str, n: int) -> AttemptActivity | None:
        return self._entries.get((task_id, n))

    def drop(self, task_id: str, n: int) -> None:
        self._entries.pop((task_id, n), None)
