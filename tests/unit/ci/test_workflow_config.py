"""Structural/security regression tests for `.github/workflows/ci-cd.yml`
(Milestone 15 commit 4).

Nothing here executes the workflow -- GitHub Actions only runs on GitHub's
own runners, which this test suite has no access to. What *is* under test
is the set of properties a silent regression could break without anyone
noticing until an incident: a permission creep, an action pinned to a
mutable tag instead of a commit SHA, or the fork-PR-cannot-publish
guard quietly disappearing in a future edit. Each of those is exactly
the kind of change a normal code review can miss in a large YAML diff,
and each is cheap to pin down as an assertion here instead.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

_WORKFLOW_PATH = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci-cd.yml"

# A ref pinned to a full 40-character lowercase-hex commit SHA -- never a
# mutable tag (`@v4`) or branch (`@main`), which a compromised upstream
# release could silently repoint.
_SHA_PIN = r"^[a-z0-9/_.-]+@[0-9a-f]{40}$"


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    with _WORKFLOW_PATH.open() as f:
        loaded: dict[str, Any] = yaml.safe_load(f)
    return loaded


def _all_uses(workflow: dict[str, Any]) -> list[str]:
    """Every `uses:` value across every step of every job."""
    refs: list[str] = []
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if "uses" in step:
                refs.append(step["uses"])
    return refs


class TestWorkflowExists:
    def test_the_file_is_valid_yaml_and_parses_to_a_mapping(self, workflow: dict[str, Any]) -> None:
        assert isinstance(workflow, dict)
        assert "jobs" in workflow


class TestLeastPrivilege:
    def test_default_permissions_are_read_only(self, workflow: dict[str, Any]) -> None:
        assert workflow["permissions"] == {"contents": "read"}

    def test_the_checks_job_does_not_elevate_permissions(self, workflow: dict[str, Any]) -> None:
        # No `permissions:` override at all -- it inherits the workflow's
        # own read-only default rather than requesting anything of its own.
        assert "permissions" not in workflow["jobs"]["checks"]

    def test_the_docker_job_requests_exactly_what_publishing_needs(
        self, workflow: dict[str, Any]
    ) -> None:
        # `packages: write` to publish; nothing broader (no `contents:
        # write`, no `id-token: write`, no `actions: write`, ...) -- an
        # addition here would be a real widening of what a compromised
        # step in this job could do.
        assert workflow["jobs"]["docker"]["permissions"] == {
            "contents": "read",
            "packages": "write",
        }


class TestActionsArePinnedToCommitShas:
    def test_every_third_party_action_is_pinned_to_a_full_commit_sha(
        self, workflow: dict[str, Any]
    ) -> None:
        refs = _all_uses(workflow)
        assert refs, "expected at least one `uses:` step -- the workflow may have changed shape"
        for ref in refs:
            assert re.match(_SHA_PIN, ref), (
                f"{ref!r} is not pinned to a full commit SHA -- a mutable tag or branch "
                "here can be silently repointed by whatever the action's own repository allows"
            )


class TestBuildGatedOnChecks:
    def test_the_docker_job_depends_on_checks_passing_first(self, workflow: dict[str, Any]) -> None:
        assert workflow["jobs"]["docker"]["needs"] == "checks"


class TestForkPullRequestsCannotPublish:
    def test_the_ghcr_login_step_is_skipped_for_pull_requests(
        self, workflow: dict[str, Any]
    ) -> None:
        login_steps = [
            step
            for step in workflow["jobs"]["docker"]["steps"]
            if "login-action" in step.get("uses", "")
        ]
        assert len(login_steps) == 1
        assert login_steps[0].get("if") == "github.event_name != 'pull_request'"

    def test_the_push_input_is_conditional_on_the_triggering_event(
        self, workflow: dict[str, Any]
    ) -> None:
        build_steps = [
            step
            for step in workflow["jobs"]["docker"]["steps"]
            if "build-push-action" in step.get("uses", "")
        ]
        assert len(build_steps) == 1
        assert "pull_request" in build_steps[0]["with"]["push"]


class TestPostgresServiceMatchesTestFixtures:
    """The `postgres` service's credentials must match every test file's
    own hardcoded `_DSN` (`postgresql://soccer_quant:soccer_quant_dev_only@
    localhost:5432/soccer_quant_dev`), or the `integration`-marked suites
    silently skip in CI instead of actually running against it."""

    def test_service_credentials_match_the_hardcoded_test_dsn(
        self, workflow: dict[str, Any]
    ) -> None:
        service_env = workflow["jobs"]["checks"]["services"]["postgres"]["env"]
        assert service_env["POSTGRES_USER"] == "soccer_quant"
        assert service_env["POSTGRES_PASSWORD"] == "soccer_quant_dev_only"
        assert service_env["POSTGRES_DB"] == "soccer_quant_dev"
        assert workflow["jobs"]["checks"]["services"]["postgres"]["ports"] == ["5432:5432"]


class TestChecksRunTheSameStepsMakeCheckRuns:
    def test_lint_format_typecheck_test_each_run_via_make(self, workflow: dict[str, Any]) -> None:
        run_steps = [step["run"] for step in workflow["jobs"]["checks"]["steps"] if "run" in step]
        assert "make lint" in run_steps
        assert "make format-check" in run_steps
        assert "make typecheck" in run_steps
        assert "make test" in run_steps
