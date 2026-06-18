from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess


class RepoSyncError(RuntimeError):
    pass


@dataclass(slots=True)
class RepoState:
    commit: str
    synced: bool


def _run_git(args: list[str], cwd: Path | None = None) -> str:
    process = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if process.returncode != 0:
        raise RepoSyncError(
            f"git {' '.join(args)} failed with code {process.returncode}: {process.stderr.strip()}"
        )
    return process.stdout.strip()


def current_commit(repo_dir: Path) -> str:
    if not (repo_dir / ".git").exists():
        return ""
    return _run_git(["rev-parse", "HEAD"], cwd=repo_dir)


def sync_repo(repo_url: str, repo_ref: str, repo_dir: Path) -> RepoState:
    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    synced = False

    if not (repo_dir / ".git").exists():
        clone_args = ["clone", "--depth", "1"]
        if repo_ref:
            clone_args.extend(["--branch", repo_ref])
        clone_args.extend([repo_url, str(repo_dir)])
        _run_git(clone_args)
        synced = True
    else:
        _run_git(["remote", "set-url", "origin", repo_url], cwd=repo_dir)
        if repo_ref:
            _run_git(["fetch", "--depth", "1", "origin", repo_ref], cwd=repo_dir)
            _run_git(["checkout", "-q", "--detach", "FETCH_HEAD"], cwd=repo_dir)
            synced = True
        else:
            before = current_commit(repo_dir)
            _run_git(["pull", "--ff-only"], cwd=repo_dir)
            after = current_commit(repo_dir)
            synced = before != after

    return RepoState(commit=current_commit(repo_dir), synced=synced)
