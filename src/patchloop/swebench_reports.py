"""Locate the summary and per-instance evidence for an official SWE-bench run."""

from dataclasses import dataclass
from pathlib import Path


def safe_artifact_path(root: Path, path: Path) -> Path:
    current = root
    for component in path.relative_to(root).parts:
        current /= component
        if current.is_symlink():
            raise ValueError(f"symlink is not allowed in grading artifacts: {current}")
    return path


@dataclass(frozen=True)
class HarnessReports:
    root: Path
    summary: Path

    def exists_in(self, workdir: Path) -> bool:
        root = safe_artifact_path(workdir, self.root)
        summary = safe_artifact_path(workdir, self.summary)
        return root.exists() or summary.exists()


def report_layouts(workdir: Path, run_id: str) -> tuple[HarnessReports, HarnessReports]:
    # Both callers set model_name_or_path to the unique run ID.
    current = HarnessReports(
        workdir / "logs/run_evaluation" / run_id, workdir / f"{run_id}.{run_id}.json"
    )
    legacy_root = workdir / "logs/evaluation" / run_id
    return current, HarnessReports(legacy_root, legacy_root / "results.json")


def require_fresh_reports(workdir: Path, layouts: tuple[HarnessReports, ...]) -> None:
    for layout in layouts:
        if layout.exists_in(workdir):
            raise FileExistsError(f"SWE-bench output already exists for this run: {layout.root}")


def locate_reports(workdir: Path, layouts: tuple[HarnessReports, ...]) -> HarnessReports:
    # An incomplete current run must not borrow the legacy summary or per-instance evidence.
    return next((layout for layout in layouts if layout.exists_in(workdir)), layouts[0])
