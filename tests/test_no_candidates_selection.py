# ruff: noqa: S101
"""An empty sealed snapshot must end in a terminal run, never a dead end.

A run left in ``selected_inputs_sealed`` without a queued generation job never
leaves that state. These tests pin the closing transition and the intent close.
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest

import src.jobs.publication as publication_jobs
import src.publication.selection as selection
from src.publication.selection import NO_CANDIDATES_ERROR_KIND, EditorialSelectionService


class _Tx:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _Uow:
    def transaction(self) -> _Tx:
        return _Tx()


class _Repo:
    """Just enough of PublicationRepository for select() on an empty snapshot."""

    def __init__(self, status: str = "candidates_sealed") -> None:
        self.status = status
        self.transitions: list[dict[str, Any]] = []

    async def lock_run(self, _conn: object, run_id: int) -> SimpleNamespace:
        return SimpleNamespace(
            id=run_id,
            status=self.status,
            selection_policy_id=None,
            edition_id=1,
            publication_type="digest_grouped",
            metadata={},
        )

    async def get_selection_policy_by_id(self, _conn: object, _policy_id: object) -> None:
        return None

    async def load_sealed_candidates(self, _conn: object, _run_id: int) -> list[Any]:
        return []

    async def transition_run(
        self,
        _conn: object,
        run_id: int,
        new_status: str,
        *,
        error_kind: str | None = None,
        completed_at: dt.datetime | None = None,
    ) -> None:
        self.transitions.append(
            {
                "run_id": run_id,
                "status": new_status,
                "error_kind": error_kind,
                "completed_at": completed_at,
            }
        )


def _service(repo: _Repo) -> EditorialSelectionService:
    return EditorialSelectionService(uow=_Uow(), repo=repo, model=object())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_empty_snapshot_closes_run_as_failed_with_explicit_kind() -> None:
    repo = _Repo()

    inputs = await _service(repo).select(7)

    assert inputs == []
    assert len(repo.transitions) == 1
    closing = repo.transitions[0]
    assert closing["status"] == "failed"
    assert closing["error_kind"] == NO_CANDIDATES_ERROR_KIND
    assert closing["completed_at"] is not None


@pytest.mark.asyncio
async def test_empty_snapshot_never_parks_run_in_sealed_state() -> None:
    repo = _Repo()

    await _service(repo).select(7)

    assert all(t["status"] != "selected_inputs_sealed" for t in repo.transitions)


@pytest.mark.asyncio
async def test_empty_snapshot_does_not_defer_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    deferred: list[int] = []

    async def record_defer(_self: EditorialSelectionService, _conn: object, run_id: int) -> None:
        deferred.append(run_id)

    monkeypatch.setattr(EditorialSelectionService, "_defer_generation", record_defer)

    await _service(_Repo()).select(7, defer_generation=True)

    assert deferred == []


@pytest.mark.asyncio
async def test_repeated_select_on_closed_empty_run_returns_without_reopening() -> None:
    # The job may run again; a run already closed must not be sealed again.
    repo = _Repo(status="failed")

    with pytest.raises(RuntimeError, match="cannot select"):
        await _service(repo).select(7)

    assert repo.transitions == []


def _job_run(status: str, error_kind: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        status=status,
        error_kind=error_kind,
        publication_type="digest_grouped",
        edition_id=1,
        metadata={"refresh_run_id": 11, "trigger": "scheduled"},
    )


class _SelectStub:
    def __init__(self, **_kwargs: object) -> None:
        pass

    async def select(self, _run_id: int) -> list[Any]:
        return []


def _install_job(
    monkeypatch: pytest.MonkeyPatch,
    *,
    run_after_select: SimpleNamespace,
    retried: bool,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    loads = [_job_run("candidates_sealed"), run_after_select]

    async def load_run(_run_id: int) -> SimpleNamespace:
        return loads.pop(0) if len(loads) > 1 else loads[0]

    async def schedule_retry(_run: Any) -> bool:
        return retried

    async def mark_intent(run: Any, *, error_kind: str, notify: bool = True) -> None:
        calls.append({"run_id": run.id, "error_kind": error_kind, "notify": notify})

    monkeypatch.setattr(publication_jobs, "_load_publication_run", load_run)
    monkeypatch.setattr(publication_jobs, "_schedule_digest_retry", schedule_retry)
    monkeypatch.setattr(publication_jobs, "_mark_publication_intent_failed", mark_intent)
    monkeypatch.setattr(publication_jobs, "get_runtime", lambda: SimpleNamespace(uow=_Uow()))
    monkeypatch.setattr(selection, "EditorialSelectionService", _SelectStub)
    return calls


@pytest.mark.asyncio
async def test_job_closes_intent_when_snapshot_was_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install_job(
        monkeypatch,
        run_after_select=_job_run("failed", NO_CANDIDATES_ERROR_KIND),
        retried=False,
    )

    await publication_jobs.select_stories_for_publication.func(SimpleNamespace(), run_id=7)

    assert calls == [{"run_id": 7, "error_kind": NO_CANDIDATES_ERROR_KIND, "notify": True}]


@pytest.mark.asyncio
async def test_job_defers_owner_notice_when_digest_retry_is_scheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _install_job(
        monkeypatch,
        run_after_select=_job_run("failed", NO_CANDIDATES_ERROR_KIND),
        retried=True,
    )

    await publication_jobs.select_stories_for_publication.func(SimpleNamespace(), run_id=7)

    assert calls == [{"run_id": 7, "error_kind": NO_CANDIDATES_ERROR_KIND, "notify": False}]


@pytest.mark.asyncio
async def test_job_leaves_normal_selection_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _install_job(
        monkeypatch,
        run_after_select=_job_run("selected_inputs_sealed"),
        retried=False,
    )

    await publication_jobs.select_stories_for_publication.func(SimpleNamespace(), run_id=7)

    assert calls == []
