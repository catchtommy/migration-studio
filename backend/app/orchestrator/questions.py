"""Agents asking people questions mid-stage.

The asking agent's worker thread blocks until the question is answered from the UI, so the agent keeps its full
working state. A server restart abandons the wait: the run fails and a retry re-runs the stage, reusing answers
already given to the same question.
"""

import threading
import time

from sqlalchemy import select

from app.config import queued_runs
from app.db.models import Question, Run, utcnow
from app.db.session import emit, session_scope

POLL_SECONDS = 0.5
RECHECK_SECONDS = 10
QUEUED_RECHECK_SECONDS = 2  # with agent workers the answer is recorded by the API, another process: no signal
SKIPPED = "The user chose not to answer. Use your best judgement and state the assumption in your output."

shutting_down = threading.Event()
_changed = threading.Condition()  # signalled when an answer or a cancellation is recorded
_version = 0


def _signal() -> None:
    """Wake the agents waiting for an answer: one of them has it now (or its question was cancelled)."""
    global _version
    with _changed:
        _version += 1
        _changed.notify_all()


class QuestionAbandoned(RuntimeError):
    pass


def ask(run_id: str, stage: str, attempt: int, question: str, options: list[str] | None = None) -> str:
    question = question.strip()
    with session_scope() as s:
        # The same question answered before in this stage gets that answer. The text is compared here, not in SQL:
        # the question is a long-text column (an NCLOB on Oracle), which Oracle can't compare with = (ORA-00932).
        answered = s.scalars(select(Question).where(
            Question.run_id == run_id, Question.stage == stage, Question.status == "answered")
            .order_by(Question.id.desc())).all()
        earlier = next((q for q in answered if (q.question or "").strip() == question), None)
        if earlier is not None:
            return earlier.answer
        q = Question(run_id=run_id, stage=stage, attempt=attempt, question=question, options=options or None)
        s.add(q)
        s.flush()
        question_id = q.id
        s.get(Run, run_id).status = "awaiting_input"
    emit(run_id, "question", f"Question: {question}", stage)

    # The question is read again when an answer or a cancellation is recorded (they happen in this process: _signal),
    # or every RECHECK_SECONDS in case one came some other way; a wait can last hours, so not every POLL_SECONDS.
    seen, checked = None, 0.0
    recheck = QUEUED_RECHECK_SECONDS if queued_runs() else RECHECK_SECONDS
    while not shutting_down.is_set():
        with _changed:
            if seen == _version and time.monotonic() - checked < recheck:
                _changed.wait(POLL_SECONDS)  # wakes on a signal; the timeout notices a shutdown
                continue
            seen = _version
        checked = time.monotonic()
        with session_scope() as s:
            q = s.get(Question, question_id)
            if q.status == "answered":
                return q.answer
            if q.status == "cancelled":
                raise QuestionAbandoned("The question was cancelled")
    cancel_open(run_id)
    raise QuestionAbandoned("Server stopped while waiting for an answer. Retry to ask again.")


def answer(question_id: int, text: str, answered_by: str) -> Question:
    """Record an answer and put the run back to running; the waiting agent picks it up on its next poll."""
    with session_scope() as s:
        q = s.get(Question, question_id)
        if q is None:
            raise KeyError(question_id)
        if q.status != "open":
            raise ValueError("This question is no longer open")
        q.status, q.answer, q.answered_by, q.answered_at = "answered", text.strip() or SKIPPED, answered_by, utcnow()
        run = s.get(Run, q.run_id)
        if run.status == "awaiting_input":
            run.status = "running"
        s.flush()
        s.expunge(q)
    _signal()  # after the commit: the waiting agent reads the answer at once
    emit(q.run_id, "answer", f"Answered by {answered_by}: {text.strip() or '(skipped)'}", q.stage)
    return q


def answered_for(run_id: str, stage: str) -> list[tuple[str, str, int]]:
    """The step's answered questions, from every attempt: (question, answer, attempt), oldest first."""
    with session_scope() as s:
        rows = s.scalars(select(Question).where(Question.run_id == run_id, Question.stage == stage,
                                                Question.status == "answered").order_by(Question.id)).all()
        return [(q.question, q.answer, q.attempt) for q in rows]


def cancel_open(run_id: str | None = None, exclude: set[str] | None = None) -> None:
    """Cancel the run's open questions (every run's without `run_id`, but the runs in `exclude`)."""
    with session_scope() as s:
        query = s.query(Question).filter(Question.status == "open")
        if run_id:
            query = query.filter(Question.run_id == run_id)
        if exclude:
            query = query.filter(Question.run_id.not_in(list(exclude)))
        query.update({Question.status: "cancelled"})
    _signal()
