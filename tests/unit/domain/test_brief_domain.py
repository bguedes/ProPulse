"""The Brief's markers and its completeness rule (story 3.9A)."""

import pytest

from propulse.domain.brief import BriefJob, ModelMarker, is_complete, is_local_host, locality
from propulse.domain.cost import Producer
from propulse.domain.ids import uuid7
from propulse.domain.jobs import JobResult, JobStatus, JobSummary


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ("ollama", "local"),
        ("lmstudio", "local"),
        ("anthropic", "hosted"),
        ("openai_compatible", "hosted"),
        ("something_new", "hosted"),
    ],
)
def test_only_the_host_providers_are_local(provider: str, expected: str) -> None:
    producer = Producer(provider=provider, model="m")
    assert locality(producer) == expected
    assert ModelMarker.of(producer).locality == expected


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [("local-vllm", "local"), ("openrouter", "hosted"), (None, "hosted")],
)
def test_an_endpoint_on_this_machine_is_local(endpoint: str | None, expected: str) -> None:
    producer = Producer(provider="openai_compatible", model="m", endpoint=endpoint)

    assert ModelMarker.of(producer, frozenset({"local-vllm"})).locality == expected


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("localhost", True),
        ("LOCALHOST.", True),
        ("api.localhost", True),
        ("127.0.0.1", True),
        ("127.3.4.5", True),
        ("::1", True),
        ("[::1]", True),
        ("host.docker.internal", True),
        ("openrouter.ai", False),
        ("10.0.0.2", False),
        ("localhost.example.com", False),
        ("", False),
    ],
)
def test_the_local_hosts_are_localhost_loopback_and_the_docker_host(host: str, local: bool) -> None:
    assert is_local_host(host) is local


def _job(
    status: JobStatus = JobStatus.FINISHED,
    result: JobResult | None = "ok",
    answers: JobResult | None = "ok",
) -> BriefJob:
    return BriefJob(
        job_id=uuid7(),
        status=status,
        result=result,
        summary=JobSummary(answers_result=answers),
    )


@pytest.mark.parametrize(
    ("job", "questions", "complete"),
    [
        (_job(), True, True),
        (_job(answers="failed"), True, False),
        (_job(answers="degraded"), False, False),
        (_job(result="failed", answers=None), True, False),
        (_job(answers=None), False, True),
        (_job(answers=None), True, False),
        (_job(JobStatus.RUNNING, None, None), False, False),
        (_job(JobStatus.QUEUED, None, None), True, False),
    ],
)
def test_a_job_decides_completeness_by_both_stages(
    job: BriefJob, questions: bool, complete: bool
) -> None:
    assert is_complete(job, adapted=True, questions=questions, current_draft=True) is complete


@pytest.mark.parametrize(("adapted", "current_draft"), [(False, True), (True, False)])
def test_a_finished_job_over_a_stale_package_is_not_complete(
    adapted: bool, current_draft: bool
) -> None:
    assert (
        is_complete(_job(), adapted=adapted, questions=True, current_draft=current_draft) is False
    )


@pytest.mark.parametrize(
    ("adapted", "questions", "current_draft", "complete"),
    [
        (True, True, True, True),
        (True, False, False, True),
        (True, True, False, False),
        (False, False, False, False),
        (False, True, True, False),
    ],
)
def test_without_a_job_the_stored_artifacts_decide(
    adapted: bool, questions: bool, current_draft: bool, complete: bool
) -> None:
    assert (
        is_complete(None, adapted=adapted, questions=questions, current_draft=current_draft)
        is complete
    )
