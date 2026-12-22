"""End-to-end tests for the full migration workflow (issue #4).

Both tests drive the real CLI (``agent.py``) against a small sample
Flask service created in a temporary directory.  AWS and model calls
are mocked out by construction: ``--offline`` selects the zero-API
engine, AWS credential variables are stripped from the environment,
and EC2 instance-metadata lookup is disabled, so no network or cloud
access is required.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT = REPO_ROOT / "agent.py"

APP_SOURCE = (
    "from flask import Flask\n\n"
    "app = Flask(__name__)\n\n\n"
    "@app.route('/')\n"
    "def home():\n"
    "    return 'ok'\n"
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture()
def sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample-service"
    repo.mkdir()
    (repo / "app.py").write_text(APP_SOURCE, encoding="utf-8")
    (repo / "requirements.txt").write_text("flask\n", encoding="utf-8")
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "e2e@example.com")
    _git(repo, "config", "user.name", "Daroga E2E")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "sample service")
    return repo


def _run_cli(repo: Path, *extra_args: str) -> subprocess.CompletedProcess:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("AWS_", "OPENAI_", "ANTHROPIC_", "GEMINI_"))
    }
    env.update(
        AWS_EC2_METADATA_DISABLED="true",
        GIT_AUTHOR_NAME="Daroga E2E",
        GIT_AUTHOR_EMAIL="e2e@example.com",
        GIT_COMMITTER_NAME="Daroga E2E",
        GIT_COMMITTER_EMAIL="e2e@example.com",
    )
    return subprocess.run(
        [sys.executable, str(AGENT), str(repo), "--offline", *extra_args],
        capture_output=True, text=True, timeout=180, env=env, cwd=REPO_ROOT,
    )


def _branches(repo: Path) -> list:
    output = _git(repo, "branch", "--format=%(refname:short)")
    return [line for line in output.splitlines() if line]


def test_audit_only_workflow(sample_repo: Path):
    report = sample_repo / "REPORT.md"
    result = _run_cli(sample_repo, "--audit-only", "--output", str(report))

    assert result.returncode == 0, result.stdout + result.stderr
    assert report.is_file()
    report_text = report.read_text(encoding="utf-8")
    assert "MIGRATE" in report_text
    # Audit-only must not generate migration artifacts or branches,
    # and must leave the source untouched.
    assert not (sample_repo / "template.yaml").exists()
    assert not [b for b in _branches(sample_repo) if b.startswith("lambda-migration-")]
    assert (sample_repo / "app.py").read_text(encoding="utf-8") == APP_SOURCE


def test_full_migration_workflow(sample_repo: Path):
    report = sample_repo / "REPORT.md"
    result = _run_cli(sample_repo, "--no-push", "--output", str(report))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "MIGRATE" in result.stdout
    migration_branches = [
        b for b in _branches(sample_repo) if b.startswith("lambda-migration-")
    ]
    assert len(migration_branches) == 1
    # The CLI restores the original branch after committing artifacts.
    assert _git(sample_repo, "branch", "--show-current") == "main"
    committed = _git(
        sample_repo, "ls-tree", "-r", "--name-only", migration_branches[0]
    ).splitlines()
    assert "template.yaml" in committed
    assert "USER.md" in committed
    assert "REPORT.md" in committed
