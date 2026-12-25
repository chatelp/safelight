"""The Safelight hub: a local daemon between AI clients and the Lightroom plugin.

AI clients (through `safelight mcp` relays) submit commands with POST /v1/rpc. Each
command becomes a job with an id, a state, optional progress and a result. The
Lightroom plugin long-polls POST /v1/plugin/poll to receive jobs, reports progress to
POST /v1/plugin/progress and posts each answer to POST /v1/plugin/result.

Before running a command that changes the catalog, the hub applies the user's policy:
read-only mode, a dry run to count the affected photos, and a confirmation step for
bulk or destructive changes. Everything listens on 127.0.0.1 only and requires the
per-install token stored in hub.json.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import secrets
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import __version__, changes, history
from .changes import ChangeStore
from .history import HistoryStore
from .paths import hub_config_path
from .policy import EDITING_COMMANDS, CommandPolicy, policy_for
from .protocol import (
    ACTIVITY_LOG_SIZE,
    APP_CLIENT,
    APP_SEEN_S,
    CLIENT_HEADER,
    CLIENT_SEEN_WINDOW_S,
    CONFIRMATION_TTL_S,
    CONNECTED_GRACE_S,
    DEFAULT_WAIT_S,
    DELIVERY_TIMEOUT_S,
    DROPPED_GRACE_S,
    JOB_RETENTION_S,
    MAX_POLL_WAIT_S,
    MAX_RETAINED_JOBS,
    MAX_WAIT_S,
    PROTOCOL_VERSION,
    TOKEN_HEADER,
    ErrorCode,
    JobState,
)
from .settings import LEGACY_LABEL, MAX_COLLECTION_NAME, Settings

LOGGER = logging.getLogger("safelight.hub")


def _error(code: str, message: str) -> dict[str, Any]:
    return {"code": code, "message": message}


def _failed(code: str, message: str) -> dict[str, Any]:
    """Response for a request refused before any job was created."""
    return {"job_id": None, "state": JobState.FAILED, "error": _error(code, message)}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _params_digest(command: str, params: dict[str, Any]) -> str:
    canonical = json.dumps([command, params], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class Job:
    id: str
    command: str
    params: dict[str, Any]
    client: str
    internal: bool = False  # the hub's own jobs (dry runs, upkeep) and the app's reads
    state: str = JobState.QUEUED
    created_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    finished_at: float | None = None
    progress: dict[str, Any] | None = None
    result: Any = None
    error: dict[str, Any] | None = None
    cancel_requested: bool = False
    # How the user approved it, when it needed approval (kept in History).
    approval: dict[str, Any] | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def finished(self) -> bool:
        return self.state in JobState.TERMINAL

    def response(self) -> dict[str, Any]:
        out: dict[str, Any] = {"job_id": self.id, "command": self.command, "state": self.state}
        if self.progress is not None:
            out["progress"] = self.progress
        if self.state == JobState.SUCCEEDED:
            out["result"] = self.result
        if self.error is not None:
            out["error"] = self.error
        if self.cancel_requested and not self.finished:
            out["cancel_requested"] = True
        if self.started_at is not None:
            end = self.finished_at or time.monotonic()
            out["duration_ms"] = round((end - self.started_at) * 1000)
        return out


# Photos to check: at most this many are kept, and the first ones are in the status.
# Safelight's own upkeep (`Hub._upkeep`): how often, how long to wait after a failure.
UPKEEP_EVERY_S = 30.0
UPKEEP_BACKOFF_S = 600.0
HUB_CLIENT = "safelight"
MAX_REVIEW = 200
REVIEW_SHOWN = 20


def _review_entry(item: Any, client: str | None = None) -> dict[str, Any] | None:
    """One photo to check, with the right types (entries come from relays or a file the
    user may edit); None when it has no usable id."""
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
        return None

    def text(value: Any, limit: int) -> str | None:
        return str(value)[:limit] if isinstance(value, str | int | float) and value != "" else None

    return {
        "id": item["id"][:80],
        "file": text(item.get("file"), 200),
        "reason": text(item.get("reason"), 300) or "",
        "client": client if client is not None else text(item.get("client"), 80),
        "added_at": text(item.get("added_at"), 40) or _now_iso(),
    }


def _load_review(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = [_review_entry(item) for item in data] if isinstance(data, list) else []
    return _unique([e for e in entries if e is not None])


def _unique(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first entry of each photo."""
    seen: set[str] = set()
    out = []
    for entry in entries:
        if entry["id"] not in seen:
            seen.add(entry["id"])
            out.append(entry)
    return out


# An approval stays in the app this long after the relay's last wait for it.
APPROVAL_SHOWN_S = 15.0


@dataclass
class PendingConfirmation:
    command: str
    digest: str
    expires_at: float
    # Shown in the app, which can approve or decline it (see `decide`).
    approval_id: str = ""
    client: str = ""
    summary: str | None = None
    reason: str = ""
    affected: int | None = None
    title: str = ""  # the change in plain words, for History
    decision: str | None = None  # approved, declined, or withdrawn (asked in the client)
    decided: asyncio.Event = field(default_factory=asyncio.Event)
    # A relay waits for the app's answer (long polls of wait_approval). Only those are
    # shown in the app: an answer nobody waits for would do nothing.
    waiting: int = 0
    waited_at: float | None = None

    def awaited(self, now: float) -> bool:
        return self.waiting > 0 or (
            self.waited_at is not None and now - self.waited_at <= APPROVAL_SHOWN_S
        )


@dataclass
class PluginInfo:
    plugin_version: str | None = None
    lightroom_version: str | None = None
    catalog: str | None = None
    session_id: str | None = None


class ActivityLog:
    """The last few hundred things that happened, for the menu bar app."""

    def __init__(self, size: int = ACTIVITY_LOG_SIZE) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=size)
        self._seq = 0

    def add(self, **event: Any) -> None:
        self._seq += 1
        self._events.append({"seq": self._seq, "time": _now_iso(), **event})

    def since(self, after: int = 0) -> dict[str, Any]:
        return {
            "last_seq": self._seq,
            "events": [event for event in self._events if event["seq"] > after],
        }


class Hub:
    """Jobs, policy and plugin presence. Transport-agnostic, so it is easy to test."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        settings_path: Path | None = None,
        review_path: Path | None = None,
        history_path: Path | None = None,
        changes_path: Path | None = None,
        collections_path: Path | None = None,
        policies: dict[str, CommandPolicy] | None = None,
        connected_grace_s: float = CONNECTED_GRACE_S,
        delivery_timeout_s: float = DELIVERY_TIMEOUT_S,
    ) -> None:
        self.started_at = time.monotonic()
        self.settings_path = settings_path
        self.settings = settings or (Settings.load(settings_path) if settings_path else Settings())
        self.policies = policies
        self.connected_grace_s = connected_grace_s
        self.delivery_timeout_s = delivery_timeout_s
        self.plugin = PluginInfo()
        self.activity = ActivityLog()
        self.shutting_down = False
        # Who started this hub: "app" (the menu bar app, which then owns it), "relay" (an
        # AI client's relay, when the app could not), or "terminal" (`safelight hub`).
        self.host = "terminal"
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._queue: deque[str] = deque()
        self._waiters: set[asyncio.Future[None]] = set()
        self._confirmations: dict[str, PendingConfirmation] = {}
        self._clients: dict[str, float] = {}
        self._active_polls = 0
        self._last_poll_end: float | None = None
        self._last_poll_start: float | None = None
        # Safelight's own upkeep in the catalog (see `_upkeep`).
        self._upkeep_task: asyncio.Task[None] | None = None
        self._collections_for: tuple[str | None, str] | None = None
        # The names last given to Lightroom (see `_follow_collections`), kept on disk.
        self.collections_path = collections_path
        self._pushed: dict[str, str] | None = None
        self._next_collections = 0.0
        self._next_tidy = 0.0
        self._app_seen: float | None = None
        # Photos waiting for the user's eye, shown in the app (see `add_review`).
        self.review_path = review_path
        self.review: list[dict[str, Any]] = _load_review(review_path)
        # What AI clients did, kept on disk 90 days (see history.py).
        self.history = HistoryStore(history_path)
        # What Safelight changed on each photo, for To check and Revert (see changes.py).
        self.changes = ChangeStore(changes_path)
        self.changes.prune()
        self._marking: set[asyncio.Task[None]] = set()
        self._mark_lock = asyncio.Lock()

    # -- presence and status ------------------------------------------------------------

    @property
    def plugin_connected(self) -> bool:
        if self._active_polls > 0:
            return True
        if self._last_poll_end is None:
            return False
        return time.monotonic() - self._last_poll_end <= self.connected_grace_s

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        last_seen = None
        if self._active_polls > 0:
            last_seen = 0.0
        elif self._last_poll_end is not None:
            last_seen = round(now - self._last_poll_end, 1)
        return {
            "hub": {
                "version": __version__,
                "protocol": PROTOCOL_VERSION,
                "pid": os.getpid(),
                "uptime_s": round(now - self.started_at, 1),
                "shutting_down": self.shutting_down,
                "host": self.host,
            },
            "plugin": {
                "connected": self.plugin_connected,
                "last_seen_s_ago": last_seen,
                # When the plugin last came for work: before Lightroom's process started,
                # it was an earlier Lightroom (see lightroom.py).
                "last_poll_s_ago": round(now - self._last_poll_start, 1)
                if self._last_poll_start is not None
                else None,
                "plugin_version": self.plugin.plugin_version,
                "lightroom_version": self.plugin.lightroom_version,
                "catalog": self.plugin.catalog,
            },
            "jobs": {
                "queued": sum(
                    1 for j in self._jobs.values() if j.state == JobState.QUEUED and not j.internal
                ),
                "running": sum(
                    1 for j in self._jobs.values() if j.state == JobState.RUNNING and not j.internal
                ),
            },
            "clients": [
                {"name": name, "last_seen_s_ago": round(now - seen, 1)}
                for name, seen in sorted(self._clients.items(), key=lambda item: -item[1])
                if now - seen <= CLIENT_SEEN_WINDOW_S
            ],
            "settings": self.settings.as_dict(),
            "app": {"connected": self.app_connected},
            "review": self.review[:REVIEW_SHOWN],
            "review_count": len(self.review),
            "approvals": [
                {
                    "id": p.approval_id,
                    "command": p.command,
                    "client": p.client,
                    "summary": p.summary,
                    "reason": p.reason,
                    "affected": p.affected,
                    "expires_in_s": round(p.expires_at - now),
                }
                for p in self._confirmations.values()
                if p.decision is None and p.expires_at > now and p.awaited(now)
            ],
        }

    # -- photos to check ---------------------------------------------------------------------

    def add_review(self, items: list[dict[str, Any]], client: str) -> int:
        """Photos an AI client changed and the user should look at: newest first, one entry
        per photo (a newer reason replaces an older one)."""
        entries = [_review_entry({**item, "added_at": None}, client) for item in items]
        # In the batch's order; for a photo given twice, the last one wins.
        added = _unique([e for e in reversed(entries) if e is not None])[::-1]
        ids = {entry["id"] for entry in added}
        self.review = (added + [e for e in self.review if e["id"] not in ids])[:MAX_REVIEW]
        self._save_review()
        return len(added)

    def review_done(self, ids: list[str]) -> int:
        before = len(self.review)
        gone = {i for i in ids if isinstance(i, str)}
        self.review = [e for e in self.review if e["id"] not in gone]
        self._save_review()
        return before - len(self.review)

    def _save_review(self) -> None:
        if self.review_path is None:
            return
        with contextlib.suppress(OSError):
            self.review_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.review_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.review, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.review_path)

    @property
    def app_connected(self) -> bool:
        return self._app_seen is not None and time.monotonic() - self._app_seen <= APP_SEEN_S

    def app_seen(self) -> None:
        self._app_seen = time.monotonic()

    # -- approvals in the app ---------------------------------------------------------------

    def _approval(self, approval_id: str) -> PendingConfirmation | None:
        for pending in self._confirmations.values():
            if pending.approval_id == approval_id and pending.expires_at > time.monotonic():
                return pending
        return None

    def decide(self, approval_id: str, decision: str) -> dict[str, Any]:
        """The app's answer: approved or declined; withdrawn when the relay stopped waiting
        and asks in the AI client instead. A declined confirmation can no longer be used."""
        pending = self._approval(approval_id)
        if pending is None or decision not in ("approved", "declined", "withdrawn"):
            return {"state": "unknown"}
        if pending.decision is None:
            pending.decision = decision
            pending.decided.set()
            if decision != "withdrawn":
                self.activity.add(
                    kind="approval",
                    client=pending.client,
                    command=pending.command,
                    affected=pending.affected,
                    state=decision,
                )
            if decision == "declined":
                self.history.add(
                    {
                        "kind": history.DECLINED,
                        "state": "declined",
                        "client": pending.client,
                        "command": pending.command,
                        "title": pending.title,
                        "photos": pending.affected,
                        "approval": {"by": "app", "decision": "declined", "reason": pending.reason},
                    }
                )
                for token, value in list(self._confirmations.items()):
                    if value is pending:
                        del self._confirmations[token]
        return {"state": pending.decision}

    async def wait_approval(self, approval_id: str, wait_s: float) -> dict[str, Any]:
        pending = self._approval(approval_id)
        if pending is None:
            # Declined ones are gone: the relay asked for it, so it was there.
            return {"state": "unknown"}
        pending.waiting += 1
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.decided.wait(), max(0.0, min(wait_s, MAX_WAIT_S)))
        finally:
            pending.waiting -= 1
            pending.waited_at = time.monotonic()
        return {"state": pending.decision or "pending"}

    # -- settings -------------------------------------------------------------------------

    def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        self.settings.update(changes)
        if self.settings_path:
            self.settings.save(self.settings_path)
        self.activity.add(kind="settings", client="local", detail=self.settings.as_dict())
        return self.settings.as_dict()

    # -- running commands -----------------------------------------------------------------

    async def run(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        client: str = "unknown",
        wait_s: float | None = None,
        confirm: str | None = None,
    ) -> dict[str, Any]:
        """Run a command for a client, applying the policy. Never retries.

        Returns the job's response: finished (succeeded / failed / cancelled), still
        running after wait_s (poll it with get_job), or confirmation_required.
        """
        params = self._prepare(command, dict(params or {}), client)
        self._clients[client] = time.monotonic()
        refusal = self._refusal(command)
        if refusal is not None:
            self._log_refusal(client, command, refusal, params)
            return refusal

        policy = policy_for(command, self.policies, params)
        approval = None
        if confirm is not None:
            pending = self._consume_confirmation(confirm, command, params)
            if pending is None:
                response = _failed(
                    ErrorCode.INVALID_CONFIRMATION,
                    "This confirmation is unknown, expired, already used, or was issued for "
                    "different parameters. Run the command again without it to get a new one.",
                )
                self._log_refusal(client, command, response, params)
                return response
            approval = {
                "by": "app" if pending.decision == "approved" else "client",
                "decision": "approved",
                "reason": pending.reason,
                "affected": pending.affected,
            }
        elif policy.mutating and (policy.destructive or policy.supports_dry_run):
            gate = await self._confirmation_gate(command, params, policy, client)
            if gate is not None:
                return gate

        # The app's own reads (its window's lists and previews) are not the user's activity:
        # kept out of the log and the menu bar's Working state, and dropped once answered.
        quiet = client == APP_CLIENT and not policy.mutating
        job = self.submit(command, params, client=client, internal=quiet)
        job.approval = approval
        response = await self.wait(job, wait_s)
        if quiet and job.finished:
            self._jobs.pop(job.id, None)
        if (
            command == "metadata.set"
            and response["state"] == JobState.SUCCEEDED
            and (params.get("fields") or {}).get("validated") is True
        ):
            self._next_tidy = 0.0  # take Safelight's color off the validated photos now
        return response

    def _labels(self) -> dict[str, str]:
        """Safelight's colors, for the plugin commands that change its lists."""
        return {
            "to_check": self.settings.change_label,
            "to_edit": self.settings.by_hand_label,
            "legacy": LEGACY_LABEL,
        }

    def _prepare(self, command: str, params: dict[str, Any], client: str) -> dict[str, Any]:
        """Adds what only the hub knows to the commands on Safelight's lists: the colors
        of the settings, and for Revert the values from before (kept by the hub). A color
        an AI client gives a photo is recorded as the user's, so that Safelight never
        takes it for the user's command (its colors are commands, see safelight.tidy)."""
        fields = params.get("fields")
        if (
            command == "metadata.set"
            and client != APP_CLIENT
            and isinstance(fields, dict)
            and "label" in fields
            and "safelight_label" not in fields
        ):
            params["fields"] = {**fields, "safelight_label": "user"}
        if command in ("safelight.state", "safelight.revert"):
            params["labels"] = self._labels()
        if command == "safelight.revert":
            uuids = params.get("uuids") if isinstance(params.get("uuids"), list) else []
            values: dict[str, Any] = {}
            for uuid_ in uuids:
                record = self.changes.get(uuid_) if isinstance(uuid_, str) else None
                found = record.revert_values()[0] if record is not None else {}
                if found:  # without any, the plugin says there is nothing to put back
                    values[uuid_] = found
            params["values"] = values
        return params

    def _refusal(self, command: str) -> dict[str, Any] | None:
        if self.shutting_down:
            return _failed(ErrorCode.HUB_UNAVAILABLE, "The Safelight hub is shutting down.")
        if self.settings.read_only and policy_for(command, self.policies).mutating:
            return _failed(
                ErrorCode.READ_ONLY_MODE,
                "Safelight is in read-only mode, so it cannot change the catalog. The user "
                "can turn read-only mode off in the Safelight settings.",
            )
        if not self.plugin_connected:
            return _failed(
                ErrorCode.LIGHTROOM_NOT_CONNECTED,
                "Lightroom Classic is not connected to Safelight. Open Lightroom Classic "
                "(with the Safelight plugin enabled) and try again.",
            )
        return None

    async def _confirmation_gate(
        self, command: str, params: dict[str, Any], policy: CommandPolicy, client: str
    ) -> dict[str, Any] | None:
        affected: int | None = None
        summary: str | None = None
        if policy.supports_dry_run:
            dry = self.submit(command, {**params, "dry_run": True}, client=client, internal=True)
            outcome = await self.wait(dry, DEFAULT_WAIT_S)
            if outcome["state"] != JobState.SUCCEEDED:
                return outcome
            plan = outcome.get("result") or {}
            affected = plan.get("affected") if isinstance(plan, dict) else None
            summary = plan.get("summary") if isinstance(plan, dict) else None

        threshold = self.settings.confirm_threshold
        if policy.destructive:
            reason = policy.reason or "This change cannot be undone easily."
        elif affected is not None and affected > threshold:
            reason = f"This change affects {affected} photos, more than the limit of {threshold}."
        else:
            return None

        token = secrets.token_urlsafe(12)
        approval_id = secrets.token_urlsafe(8)
        self._confirmations[token] = PendingConfirmation(
            command=command,
            digest=_params_digest(command, params),
            expires_at=time.monotonic() + CONFIRMATION_TTL_S,
            approval_id=approval_id,
            client=client,
            summary=summary,
            reason=reason,
            affected=affected,
            title=history.describe(command, params),
        )
        self.activity.add(
            kind="confirmation_required",
            client=client,
            command=command,
            affected=affected,
            detail=reason,
        )
        return {
            "job_id": None,
            "state": JobState.CONFIRMATION_REQUIRED,
            "confirmation": {
                "token": token,
                "command": command,
                "affected": affected,
                "summary": summary,
                "reason": reason,
                "expires_in_s": int(CONFIRMATION_TTL_S),
                "approval_id": approval_id,
                "instructions": "Show this to the user and ask for approval. Only if they "
                "approve, run the same command with the same parameters and this token.",
            },
        }

    def _consume_confirmation(
        self, token: str, command: str, params: dict[str, Any]
    ) -> PendingConfirmation | None:
        pending = self._confirmations.pop(token, None)
        if pending is None or pending.expires_at < time.monotonic():
            return None
        if pending.command != command or pending.digest != _params_digest(command, params):
            return None
        return pending

    def _log_refusal(
        self, client: str, command: str, response: dict[str, Any], params: dict[str, Any]
    ) -> None:
        self.activity.add(
            kind="job",
            client=client,
            command=command,
            state=response["state"],
            error=(response.get("error") or {}).get("code"),
        )
        mutating = policy_for(command, self.policies, params).mutating
        if client == APP_CLIENT and not mutating:
            return  # the window's own reads, as when they run (see `run`)
        self._record(
            command,
            params,
            mutating=mutating,
            client=client,
            state=response["state"],
            error=response.get("error"),
        )

    # -- jobs -----------------------------------------------------------------------------

    def submit(
        self, command: str, params: dict[str, Any], *, client: str, internal: bool = False
    ) -> Job:
        job = Job(
            id=uuid.uuid4().hex, command=command, params=params, client=client, internal=internal
        )
        self._jobs[job.id] = job
        self._queue.append(job.id)
        self._wake_pollers()
        return job

    async def wait(self, job: Job, wait_s: float | None) -> dict[str, Any]:
        wait = DEFAULT_WAIT_S if wait_s is None else max(0.0, min(wait_s, MAX_WAIT_S))
        deadline = time.monotonic() + wait
        while not job.finished:
            remaining = deadline - time.monotonic()
            if job.state == JobState.QUEUED:
                undelivered_at = job.created_at + self.delivery_timeout_s
                remaining = min(remaining, undelivered_at - time.monotonic())
            if remaining <= 0:
                self._expire_undelivered(job)
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(job.done.wait(), remaining)
        return job.response()

    def get_job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            return _failed(ErrorCode.UNKNOWN_JOB, f"No job with id {job_id}.")
        if job.state == JobState.QUEUED:
            with contextlib.suppress(ValueError):
                self._queue.remove(job.id)
            self._finish(job, JobState.CANCELLED, error=_error(ErrorCode.CANCELLED, "Cancelled."))
        elif job.state == JobState.RUNNING:
            # Lightroom learns about it at its next progress report; commands without
            # progress reports run to completion.
            job.cancel_requested = True
        return job.response()

    def recent_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        jobs = [j for j in reversed(self._jobs.values()) if not j.internal]
        return [dict(j.response(), client=j.client) for j in jobs[:limit]]

    def _expire_undelivered(self, job: Job) -> None:
        if job.state != JobState.QUEUED:
            return
        if time.monotonic() - job.created_at < self.delivery_timeout_s:
            return
        with contextlib.suppress(ValueError):
            self._queue.remove(job.id)
        self._finish(
            job,
            JobState.CANCELLED,
            error=_error(
                ErrorCode.NOT_DELIVERED,
                f"Lightroom did not pick up '{job.command}' in time; it was not run.",
            ),
        )

    def _finish(
        self,
        job: Job,
        state: str,
        *,
        result: Any = None,
        error: dict[str, Any] | None = None,
        values: dict[str, Any] | None = None,
    ) -> None:
        if job.finished:
            return
        # The values before and after an edit (`values`, beside the plugin's answer) go
        # to History, never to the AI client.
        if isinstance(result, dict) and "changes" in result:
            result = {k: v for k, v in result.items() if k != "changes"}
        job.state = state
        job.result = result
        job.error = error
        job.finished_at = time.monotonic()
        job.done.set()
        if not job.internal:
            duration = None
            if job.started_at is not None:
                duration = round((job.finished_at - job.started_at) * 1000)
            self.activity.add(
                kind="job",
                job_id=job.id,
                client=job.client,
                command=job.command,
                state=state,
                duration_ms=duration,
                error=(error or {}).get("code"),
            )
            self._record(
                job.command,
                job.params,
                mutating=policy_for(job.command, self.policies, job.params).mutating,
                client=job.client,
                state=state,
                result=result,
                error=error,
                approval=job.approval,
                values=values,
            )
        if state in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED):
            try:
                self._after_edit(job, result, values)
            except Exception:
                LOGGER.exception("Cannot update Safelight's lists after %s", job.command)

    # -- Safelight's lists: To check and To edit by hand --------------------------------

    def _after_edit(self, job: Job, result: Any, values: dict[str, Any] | None) -> None:
        """After an AI client's edit, puts the photos it changed visibly in To check (the
        kinds the user chose in Settings), or takes a kind off when the edit put it back
        as it was. After a Revert, forgets the values of the photos put back."""
        result = result if isinstance(result, dict) else {}
        if job.command == "safelight.revert":
            reverted = [u for u in result.get("reverted") or [] if isinstance(u, str)]
            self.changes.forget(reverted)
            self.review_done(reverted)
            return
        if job.command not in EDITING_COMMANDS or job.client in (APP_CLIENT, HUB_CLIENT):
            return
        found = (values or {}).get("changes")
        if not isinstance(found, list) or not found:
            return
        if (job.params or {}).get("history_name") == changes.PUT_BACK:
            # undo_straighten puts the geometry back and moves the photo to To edit by
            # hand itself; Safelight's other changes stay to check.
            self.changes.forget_kind(
                [
                    c["uuid"]
                    for c in found
                    if isinstance(c, dict) and isinstance(c.get("uuid"), str)
                ],
                "geometry",
            )
            return
        records = {
            r.uuid: r
            for r in self.changes.add(found, command=job.command, client=job.client, result=result)
        }
        enabled = set(self.settings.to_check)
        groups: dict[tuple[tuple[str, ...], tuple[str, ...]], list[str]] = {}
        for change in found:
            if not isinstance(change, dict) or change.get("uuid") not in records:
                continue
            record = records[change["uuid"]]
            now = record.kinds(self.settings.to_check_exposure)
            keys = set(change.get("before") or {}) | set(change.get("after") or {})
            touched = {kind for key in keys if (kind := changes.kind_of(key))}
            if job.command == "develop.apply_preset":
                touched.add("preset")
            # Only the kinds this edit changed: a kind moved to To edit by hand stays there.
            add = tuple(changes.words(touched & now & enabled))
            remove = tuple(changes.words(touched - now))
            if add or remove:
                groups.setdefault((add, remove), []).append(record.uuid)
        # Photos past the plugin's limit for values (1,000 per edit): changed the same way,
        # so they get the kinds the others got, without values for Revert.
        limited = (values or {}).get("changes_limited")
        uuids = (job.params or {}).get("uuids")
        if isinstance(limited, int) and limited > 0 and isinstance(uuids, list):
            # The plugin reads the values of the first photos, validated ones left out.
            validated = {u for u in result.get("validated") or [] if isinstance(u, str)}
            failed = {f.get("uuid") for f in result.get("failures") or [] if isinstance(f, dict)}
            kept = [u for u in uuids if isinstance(u, str) and u not in validated]
            kinds = sorted({word for add, _ in groups for word in add})
            rest = [u for u in kept[changes.VALUES_PHOTOS :] if u not in failed]
            if kinds and rest:
                groups.setdefault((tuple(kinds), ()), []).extend(rest)
        for (add, remove), uuids in groups.items():
            params = {"uuids": uuids, "action": "check", "labels": self._labels()}
            if add:
                params["add"] = list(add)
            if remove:
                params["remove"] = list(remove)
            self._mark(params)

    def _mark(self, params: dict[str, Any]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._run_mark(params))
        self._marking.add(task)
        task.add_done_callback(self._marking.discard)

    async def _run_mark(self, params: dict[str, Any]) -> None:
        # One after the other, in the order of the edits (an add then a remove must not swap).
        async with self._mark_lock:
            if self.settings.read_only or self.shutting_down or not self.plugin_connected:
                return
            job = self.submit("safelight.state", params, client=HUB_CLIENT, internal=True)
            outcome = await self.wait(job, MAX_WAIT_S)  # until it ends: the next one waits
        if outcome is not None and outcome.get("state") != JobState.SUCCEEDED:
            LOGGER.warning("Safelight's To check list: %s", outcome.get("error"))

    def photo_changes(self, uuid_: str) -> dict[str, Any]:
        """What Safelight changed on a photo since the user last checked it (the app's
        inspector): the values before and after, and who asked."""
        record = self.changes.get(uuid_)
        if record is None:
            return {"uuid": uuid_, "values": [], "clients": [], "can_revert": False}
        rows = history.group_changes(
            [{"uuid": uuid_, "before": record.before, "after": record.after}]
        )
        values, cannot = record.revert_values()
        return {
            "uuid": uuid_,
            "kinds": changes.words(record.kinds(self.settings.to_check_exposure)),
            "preset": record.preset,
            "values": rows[0]["values"] if rows else [],
            "clients": record.clients or [],
            "updated": datetime.fromtimestamp(record.updated, UTC).isoformat(timespec="seconds")
            if record.updated
            else None,
            "can_revert": bool(values),
            "cannot_revert": [history.label(key) for key in cannot],
        }

    def _record(self, command: str, params: dict[str, Any], **details: Any) -> None:
        """Adds a command to History. History never breaks a command or the hub."""
        try:
            entry, values = history.job_entry(command, params, **details)
            self.history.add(entry, values)
        except Exception:
            LOGGER.exception("Cannot add %s to History", command)

    # -- plugin side ----------------------------------------------------------------------

    async def poll(self, info: dict[str, Any], wait_s: float) -> dict[str, Any]:
        """Hand queued jobs to the plugin, waiting up to wait_s for one to arrive."""
        self._update_plugin_info(info)
        self._active_polls += 1
        self._last_poll_start = time.monotonic()
        try:
            deadline = time.monotonic() + max(0.0, min(wait_s, MAX_POLL_WAIT_S))
            while True:
                commands = self._take_queued()
                remaining = deadline - time.monotonic()
                if commands or remaining <= 0 or self.shutting_down:
                    return {"session_id": self.plugin.session_id, "commands": commands}
                waiter = asyncio.get_running_loop().create_future()
                self._waiters.add(waiter)
                try:
                    await asyncio.wait_for(waiter, remaining)
                except TimeoutError:
                    pass
                finally:
                    self._waiters.discard(waiter)
        finally:
            self._active_polls -= 1
            self._last_poll_end = time.monotonic()

    async def poll_while(
        self, info: dict[str, Any], wait_s: float, gone: Awaitable[Any]
    ) -> dict[str, Any] | None:
        """`poll`, given up (None) as soon as `gone` ends: the plugin closed the connection.
        Lightroom quit, or the plugin is reloading and comes back within seconds."""
        poll = asyncio.ensure_future(self.poll(info, wait_s))
        left = asyncio.ensure_future(gone)
        try:
            await asyncio.wait({poll, left}, return_when=asyncio.FIRST_COMPLETED)
            if not left.done():
                return poll.result()
            poll.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                # It may have taken jobs at that very moment: nobody got them.
                self._put_back((await poll)["commands"])
            early = max(0.0, self.connected_grace_s - DROPPED_GRACE_S)
            self._last_poll_end = time.monotonic() - early
            return None
        finally:
            poll.cancel()
            left.cancel()

    def report_progress(self, message: dict[str, Any]) -> dict[str, Any]:
        job = self._jobs.get(str(message.get("id")))
        if job is None or job.finished:
            return {"accepted": False, "cancel": True}
        job.progress = {key: message[key] for key in ("done", "total", "message") if key in message}
        return {"accepted": True, "cancel": job.cancel_requested}

    def deliver_result(self, message: dict[str, Any]) -> bool:
        job = self._jobs.get(str(message.get("id")))
        if job is None or job.finished:
            return False
        values = message.get("history") if isinstance(message.get("history"), dict) else None
        if message.get("success"):
            self._finish(job, JobState.SUCCEEDED, result=message.get("result"), values=values)
        else:
            raw = message.get("error") or {}
            code = str(raw.get("code") or ErrorCode.COMMAND_FAILED)
            state = JobState.CANCELLED if code == ErrorCode.CANCELLED else JobState.FAILED
            self._finish(
                job,
                state,
                error=_error(code, str(raw.get("message") or "Lightroom reported an error")),
                values=values,
            )
        return True

    def shutdown(self) -> None:
        """Release held plugin polls at once so the server can stop without waiting for them."""
        self.shutting_down = True
        self._wake_pollers()
        if self._upkeep_task is not None:
            self._upkeep_task.cancel()

    # -- housekeeping ---------------------------------------------------------------------

    def maintenance(self) -> None:
        """Called every second or so: timeouts, disconnections, pruning."""
        now = time.monotonic()
        for job in list(self._jobs.values()):
            if job.state == JobState.QUEUED:
                self._expire_undelivered(job)
            elif job.state == JobState.RUNNING and not self.plugin_connected:
                self._finish(
                    job,
                    JobState.FAILED,
                    error=_error(
                        ErrorCode.LIGHTROOM_DISCONNECTED,
                        f"Lightroom disconnected while running '{job.command}'. It may or may "
                        "not have completed.",
                    ),
                )
        for token, pending in list(self._confirmations.items()):
            if pending.expires_at < now:
                del self._confirmations[token]
        while len(self._jobs) > MAX_RETAINED_JOBS:
            oldest = next(iter(self._jobs.values()))
            if not oldest.finished:
                break
            self._jobs.popitem(last=False)
        for job_id, job in list(self._jobs.items()):
            if job.finished and job.finished_at and now - job.finished_at > JOB_RETENTION_S:
                del self._jobs[job_id]
        for token, pending in list(self._confirmations.items()):
            if pending.expires_at < now:
                del self._confirmations[token]
        self._start_upkeep(now)

    # -- Safelight's own upkeep in the catalog ---------------------------------------------

    def _start_upkeep(self, now: float) -> None:
        busy = self._upkeep_task is not None and not self._upkeep_task.done()
        if busy or self.shutting_down or self.settings.read_only or not self.plugin_connected:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # called outside the event loop (tests)
        self._upkeep_task = loop.create_task(self._upkeep(now))

    async def _upkeep(self, now: float) -> None:
        """Keeps Safelight's smart collections as the settings name them (once per
        Lightroom session or change), and every half minute takes Safelight's color off
        the photos the user validated, and those photos off the list of photos to check."""
        wanted = (self.plugin.session_id, json.dumps(self.settings.collections, sort_keys=True))
        if wanted != self._collections_for and now >= self._next_collections:
            # First take in what the user renamed or deleted in Lightroom since the names
            # were last given to it (also while the hub was away), so it is not undone.
            await self._follow_collections()
            names = dict(self.settings.collections)
            pushed = dict(names)
            params = {"set": names.pop("set"), "names": names}
            outcome = await self._internal("safelight.collections", params)
            if outcome is None:
                return
            if outcome["state"] == JobState.SUCCEEDED:
                self._collections_for = (
                    self.plugin.session_id,
                    json.dumps(pushed, sort_keys=True),
                )
                self._set_pushed(pushed)
            else:  # an older plugin, or Lightroom busy: tried again later
                self._next_collections = now + UPKEEP_BACKOFF_S
                LOGGER.warning("Safelight's collections: %s", outcome.get("error"))
        if now < self._next_tidy:
            return
        params = {
            "validated_label": self.settings.validated_label,
            "legacy_label": LEGACY_LABEL,
            "labels": self._labels(),
            "check": [entry["id"] for entry in self.review],
        }
        outcome = await self._internal("safelight.tidy", params)
        if outcome is None:
            return
        if outcome["state"] != JobState.SUCCEEDED:
            self._next_tidy = now + UPKEEP_BACKOFF_S  # an older plugin, or Lightroom busy
            LOGGER.warning("Safelight's colors of validated photos: %s", outcome.get("error"))
            return
        self._next_tidy = now + UPKEEP_EVERY_S
        result = outcome.get("result") or {}
        changed = result.get("changed") or []
        if changed:
            count = len(changed)
            self.activity.add(
                kind="job",
                client=HUB_CLIENT,
                command="safelight.tidy",
                state=JobState.SUCCEEDED,
                affected=count,
                detail=f"{count} validated photo{'s' if count > 1 else ''} lost Safelight's color",
            )
            self.history.add(
                {
                    "kind": history.SAFELIGHT,
                    "state": JobState.SUCCEEDED,
                    "client": HUB_CLIENT,
                    "command": "safelight.tidy",
                    "title": history.describe("safelight.tidy", {}),
                    "photos": count,
                },
                {"params": {}, "photos": [u for u in changed if isinstance(u, str)], "changes": []},
            )
        if result.get("validated"):
            self.review_done(list(result["validated"]))
        self._color_commands(result)
        recolored = [u for u in result.get("recolored") or [] if isinstance(u, str)]
        if recolored:
            self.history.add(
                {
                    "kind": history.SAFELIGHT,
                    "state": JobState.SUCCEEDED,
                    "client": HUB_CLIENT,
                    "command": "safelight.tidy",
                    "title": "Recolored the photos in Safelight's lists",
                    "photos": len(recolored),
                },
                {"params": {}, "photos": recolored, "changes": []},
            )
        if wanted == self._collections_for:
            await self._follow_collections()  # renamed or deleted in Lightroom

    async def _follow_collections(self) -> None:
        """A Safelight collection renamed in Lightroom takes its new name in the settings;
        one deleted there gets no name, so Safelight does not create it again. Per name, a
        change made in Settings since the names were last given to Lightroom wins."""
        base = self._pushed_names
        if base is None:
            return  # never given to Lightroom from here: the settings' names win
        outcome = await self._internal("safelight.collections_state", {})
        if outcome is None or outcome.get("state") != JobState.SUCCEEDED:
            return  # an older plugin, or Lightroom busy: tried again at the next upkeep
        found = (outcome.get("result") or {}).get("collections")
        if not isinstance(found, dict):
            return  # none known yet (an empty answer comes as a list)
        current = dict(self.settings.collections)  # read after the wait: the user may have saved
        merged = dict(current)
        for key, item in found.items():
            if key not in current or not isinstance(item, dict):
                continue
            if current[key] != base.get(key):
                continue  # changed in Settings meanwhile: given to Lightroom next
            if item.get("deleted"):
                if key != "set":  # the set keeps its name: it needs one
                    merged[key] = ""
                continue
            name = item.get("name")
            if isinstance(name, str) and 0 < len(name.strip()) <= MAX_COLLECTION_NAME:
                merged[key] = name.strip()
        if merged == current:
            return
        try:
            self.update_settings({"collections": merged})
        except ValueError:  # two collections given the same name in Lightroom
            LOGGER.warning("Safelight's collections as renamed in Lightroom: %s", merged)
            return
        if current == base:  # nothing else waits to be given to Lightroom
            self._set_pushed(merged)
            self._collections_for = (self.plugin.session_id, json.dumps(merged, sort_keys=True))

    @property
    def _pushed_names(self) -> dict[str, str] | None:
        if self._pushed is None and self.collections_path and self.collections_path.exists():
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(self.collections_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._pushed = {k: v for k, v in data.items() if isinstance(v, str)}
        return self._pushed

    def _set_pushed(self, names: dict[str, str]) -> None:
        """The names last given to Lightroom, kept on disk: a hub started later still
        knows what the user changed in Lightroom since."""
        self._pushed = dict(names)
        if self.collections_path:
            with contextlib.suppress(OSError):
                self.collections_path.write_text(json.dumps(names), encoding="utf-8")

    def _color_commands(self, result: dict[str, Any]) -> None:
        """What the user did in Lightroom with Safelight's colors (safelight.tidy), in
        History; validated photos no longer need their values from before."""
        cleared = [u for u in result.get("cleared") or [] if isinstance(u, str)]
        commands = result.get("commands") if isinstance(result.get("commands"), dict) else {}

        def ids(name: str) -> list[str]:
            found = commands.get(name)
            return [u for u in found if isinstance(u, str)] if isinstance(found, list) else []

        validated = ids("validated")
        self.changes.forget(cleared + validated)
        if validated:
            self.review_done(validated)
        by_hand = self.settings.collections.get("by_hand") or "To edit by hand"
        titles = {
            "validated": f"Validated in Lightroom: {self.settings.change_label} removed",
            "to_edit": f"Moved to {by_hand} in Lightroom: {self.settings.by_hand_label} set",
            "done": f"Marked as done in Lightroom: {self.settings.by_hand_label} removed",
        }
        for name, title in titles.items():
            photos = ids(name)
            if not photos:
                continue
            self.history.add(
                {
                    "kind": history.CHANGE,
                    "state": JobState.SUCCEEDED,
                    "client": APP_CLIENT,
                    "command": "safelight.tidy",
                    "title": title,
                    "photos": len(photos),
                },
                {"params": {}, "photos": photos, "changes": []},
            )
            self.activity.add(
                kind="job",
                client=APP_CLIENT,
                command="safelight.tidy",
                state=JobState.SUCCEEDED,
                affected=len(photos),
                detail=title,
            )

    async def _internal(self, command: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """Runs one upkeep command; None when it must not run now (read-only, stopping)."""
        if self.settings.read_only or self.shutting_down or not self.plugin_connected:
            return None
        job = self.submit(command, params, client=HUB_CLIENT, internal=True)
        return await self.wait(job, DEFAULT_WAIT_S)

    # -- internals ------------------------------------------------------------------------

    def _update_plugin_info(self, info: dict[str, Any]) -> None:
        session_id = info.get("session_id") or self.plugin.session_id or uuid.uuid4().hex
        self.plugin = PluginInfo(
            plugin_version=info.get("plugin_version"),
            lightroom_version=info.get("lightroom_version"),
            catalog=info.get("catalog"),
            session_id=session_id,
        )

    def _take_queued(self) -> list[dict[str, Any]]:
        out = []
        while self._queue:
            job = self._jobs.get(self._queue.popleft())
            if job is None or job.state != JobState.QUEUED:
                continue
            job.state = JobState.RUNNING
            job.started_at = time.monotonic()
            out.append({"id": job.id, "command": job.command, "params": job.params})
        return out

    def _put_back(self, commands: list[dict[str, Any]]) -> None:
        for command in reversed(commands):
            job = self._jobs.get(command["id"])
            if job is not None and job.state == JobState.RUNNING:
                job.state = JobState.QUEUED
                job.started_at = None
                self._queue.appendleft(job.id)
        if commands:
            self._wake_pollers()

    def _wake_pollers(self) -> None:
        for waiter in list(self._waiters):
            if not waiter.done():
                waiter.set_result(None)


# -- HTTP layer -------------------------------------------------------------------------

Handler = Callable[[Request], Awaitable[Response]]


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def build_app(
    hub: Hub,
    token: str,
    lifespan: Callable[[Starlette], contextlib.AbstractAsyncContextManager[None]] | None = None,
) -> Starlette:
    def guard(handler: Handler) -> Handler:
        async def wrapped(request: Request) -> Response:
            # Browsers always send Origin on cross-site requests: no web page may talk to the hub.
            if request.headers.get("origin"):
                return JSONResponse(
                    _failed(ErrorCode.BAD_REQUEST, "browser requests are refused"), 403
                )
            host = (request.headers.get("host") or "").split(":")[0]
            if host not in {"127.0.0.1", "localhost"}:
                return JSONResponse(_failed(ErrorCode.BAD_REQUEST, "unexpected Host"), 403)
            if not secrets.compare_digest(request.headers.get(TOKEN_HEADER, ""), token):
                return JSONResponse(_failed(ErrorCode.BAD_REQUEST, "missing or wrong token"), 401)
            return await handler(request)

        return wrapped

    async def read_json(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return {}
        return body if isinstance(body, dict) else {}

    def client_of(request: Request) -> str:
        return (request.headers.get(CLIENT_HEADER) or "unknown")[:80]

    async def status(request: Request) -> Response:
        if client_of(request) == APP_CLIENT:
            hub.app_seen()
        return JSONResponse(hub.status())

    async def review(request: Request) -> Response:
        if request.method == "POST":
            body = await read_json(request)
            added = body.get("add") if isinstance(body.get("add"), list) else []
            done = body.get("done") if isinstance(body.get("done"), list) else []
            count = hub.add_review([i for i in added if isinstance(i, dict)], client_of(request))
            removed = hub.review_done(done)
            return JSONResponse({"added": count, "removed": removed, "count": len(hub.review)})
        return JSONResponse({"review": hub.review})

    async def approval(request: Request) -> Response:
        approval_id = request.path_params["approval_id"]
        if request.method == "POST":
            body = await read_json(request)
            return JSONResponse(hub.decide(approval_id, str(body.get("decision"))))
        wait = _to_float(request.query_params.get("wait_s")) or 0.0
        return JSONResponse(await hub.wait_approval(approval_id, wait))

    async def rpc(request: Request) -> Response:
        body = await read_json(request)
        command = body.get("command")
        if not isinstance(command, str) or not command:
            return JSONResponse(_failed(ErrorCode.BAD_REQUEST, "command is required"), 400)
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        confirm = body.get("confirm") if isinstance(body.get("confirm"), str) else None
        result = await hub.run(
            command,
            params,
            client=client_of(request),
            wait_s=_to_float(body.get("wait_s")),
            confirm=confirm,
        )
        return JSONResponse(result)

    async def get_job(request: Request) -> Response:
        job = hub.get_job(request.path_params["job_id"])
        if job is None:
            return JSONResponse(_failed(ErrorCode.UNKNOWN_JOB, "No such job."), 404)
        wait = _to_float(request.query_params.get("wait_s")) or 0.0
        return JSONResponse(await hub.wait(job, wait))

    async def cancel_job(request: Request) -> Response:
        return JSONResponse(hub.cancel_job(request.path_params["job_id"]))

    async def list_jobs(_: Request) -> Response:
        return JSONResponse({"jobs": hub.recent_jobs()})

    async def history_page(request: Request) -> Response:
        query = request.query_params
        try:
            limit = max(1, min(int(query.get("limit", history.PAGE_SIZE)), 500))
        except ValueError:
            limit = history.PAGE_SIZE
        page = hub.history.page(
            show=query.get("show", "changes"),
            client=query.get("client") or None,
            before=query.get("before") or None,
            limit=limit,
        )
        return JSONResponse(page)

    async def history_sessions(request: Request) -> Response:
        query = request.query_params
        try:
            limit = max(1, min(int(query.get("limit", history.SESSIONS_PAGE)), 100))
        except ValueError:
            limit = history.SESSIONS_PAGE
        page = hub.history.sessions(
            show=query.get("show", "changes"),
            client=query.get("client") or None,
            day=query.get("day") or None,
            before=query.get("before") or None,
            limit=limit,
        )
        return JSONResponse(page)

    async def history_entry(request: Request) -> Response:
        entry = hub.history.entry(request.path_params["entry_id"])
        if entry is None:
            return JSONResponse(_failed(ErrorCode.BAD_REQUEST, "No such entry in History."), 404)
        return JSONResponse(entry)

    async def photo_changes(request: Request) -> Response:
        return JSONResponse(hub.photo_changes(request.path_params["photo_id"]))

    async def activity(request: Request) -> Response:
        after = int(_to_float(request.query_params.get("after")) or 0)
        return JSONResponse(hub.activity.since(after))

    async def settings(request: Request) -> Response:
        if request.method == "PUT":
            try:
                return JSONResponse(hub.update_settings(await read_json(request)))
            except ValueError as exc:
                return JSONResponse(_failed(ErrorCode.BAD_REQUEST, str(exc)), 400)
        return JSONResponse(hub.settings.as_dict())

    async def plugin_poll(request: Request) -> Response:
        body = await read_json(request)
        protocol = body.get("protocol")
        if protocol != PROTOCOL_VERSION:
            return JSONResponse(
                _failed(
                    ErrorCode.BAD_REQUEST,
                    f"protocol mismatch: plugin speaks {protocol}, hub speaks {PROTOCOL_VERSION}",
                ),
                409,
            )
        wait = _to_float(body.get("wait_s"))

        async def gone() -> None:
            while (await request.receive())["type"] != "http.disconnect":
                pass

        answer = await hub.poll_while(body, MAX_POLL_WAIT_S if wait is None else wait, gone())
        return JSONResponse(answer or {"commands": []})  # nobody reads it when it left

    async def plugin_progress(request: Request) -> Response:
        return JSONResponse(hub.report_progress(await read_json(request)))

    async def plugin_result(request: Request) -> Response:
        accepted = hub.deliver_result(await read_json(request))
        return JSONResponse({"accepted": accepted})

    return Starlette(
        routes=[
            Route("/v1/status", guard(status), methods=["GET"]),
            Route("/v1/rpc", guard(rpc), methods=["POST"]),
            Route("/v1/jobs", guard(list_jobs), methods=["GET"]),
            Route("/v1/jobs/{job_id}", guard(get_job), methods=["GET"]),
            Route("/v1/jobs/{job_id}/cancel", guard(cancel_job), methods=["POST"]),
            Route("/v1/activity", guard(activity), methods=["GET"]),
            Route("/v1/history", guard(history_page), methods=["GET"]),
            Route("/v1/history/sessions", guard(history_sessions), methods=["GET"]),
            Route("/v1/history/{entry_id}", guard(history_entry), methods=["GET"]),
            Route("/v1/changes/{photo_id}", guard(photo_changes), methods=["GET"]),
            Route("/v1/settings", guard(settings), methods=["GET", "PUT"]),
            Route("/v1/approvals/{approval_id}", guard(approval), methods=["GET", "POST"]),
            Route("/v1/review", guard(review), methods=["GET", "POST"]),
            Route("/v1/plugin/poll", guard(plugin_poll), methods=["POST"]),
            Route("/v1/plugin/progress", guard(plugin_progress), methods=["POST"]),
            Route("/v1/plugin/result", guard(plugin_result), methods=["POST"]),
        ],
        lifespan=lifespan,
    )


def write_hub_config(path: Path, port: int, token: str) -> None:
    """Write hub.json readable by the current user only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    payload = {
        "port": port,
        "token": token,
        "pid": os.getpid(),
        "version": __version__,
        "protocol": PROTOCOL_VERSION,
        "started_at": time.time(),
    }
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.replace(tmp, path)


class _UvicornServer(uvicorn.Server):
    """uvicorn server that tells the hub to release long polls as soon as shutdown starts."""

    def __init__(self, config: uvicorn.Config, on_exit: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_exit = on_exit

    def handle_exit(self, sig: int, frame: Any) -> None:
        self._on_exit()
        super().handle_exit(sig, frame)


class HubServer:
    """Runs the hub over HTTP on 127.0.0.1 and publishes hub.json once listening."""

    def __init__(
        self,
        home: Path,
        port: int,
        hub: Hub | None = None,
        *,
        host: str = "terminal",
        parent_pid: int | None = None,
    ) -> None:
        self.home = home
        self.requested_port = port
        self.token = secrets.token_urlsafe(32)
        self.hub = hub or Hub(
            settings_path=home / "settings.json",
            review_path=home / "review.json",
            history_path=home / "history",
            changes_path=home / "changes",
            collections_path=home / "collections.json",
        )
        self.hub.host = host
        # The app passes its own process id: if the app goes away without stopping the
        # hub (a crash), the hub notices it has a new parent and stops too.
        self.parent_pid = parent_pid
        self.port: int | None = None
        config = uvicorn.Config(
            build_app(self.hub, self.token, lifespan=self._lifespan),
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=3,
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = _UvicornServer(config, on_exit=self._begin_shutdown)

    def _begin_shutdown(self) -> None:
        # May run inside a signal handler: hand the work to the event loop thread-safely.
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self.hub.shutdown)

    @contextlib.asynccontextmanager
    async def _lifespan(self, _: Starlette) -> AsyncIterator[None]:
        # Runs inside uvicorn's shutdown, so hub.json is removed even on SIGTERM / Ctrl-C
        # (uvicorn re-raises those signals once it has shut down).
        watchdog = asyncio.create_task(self._watch())
        try:
            yield
        finally:
            watchdog.cancel()
            self._remove_config()

    async def serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        await self._server.serve()

    def stop(self) -> None:
        self._begin_shutdown()
        self._server.should_exit = True

    async def _watch(self) -> None:
        while not self._server.started:
            await asyncio.sleep(0.02)
        sockets = [s for server in self._server.servers for s in server.sockets]
        self.port = sockets[0].getsockname()[1]
        write_hub_config(hub_config_path(self.home), self.port, self.token)
        LOGGER.info("Safelight hub %s listening on 127.0.0.1:%s", __version__, self.port)
        while True:
            await asyncio.sleep(1)
            if self.parent_pid is not None and os.getppid() != self.parent_pid:
                LOGGER.info("Safelight app %s is gone: stopping the hub", self.parent_pid)
                self.stop()
                return
            self.hub.maintenance()

    def _remove_config(self) -> None:
        path = hub_config_path(self.home)
        with contextlib.suppress(OSError, json.JSONDecodeError):
            if json.loads(path.read_text()).get("pid") == os.getpid():
                path.unlink()


def run_hub(home: Path, port: int, host: str = "terminal", parent_pid: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(HubServer(home, port, host=host, parent_pid=parent_pid).serve())
