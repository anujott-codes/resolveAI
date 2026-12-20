from difflib import unified_diff

from app.agent.tools import Investigation
from app.models.indexing import Snapshot
from app.retrieval.search import read
from app.schemas.chat import Change, Edit


def changes(run: Investigation, row: Snapshot, edits: list[Edit], cited: set[str]) -> list[Change]:
    verified: list[Change] = []
    for edit in edits:
        src = run.evidence.get(edit.evidence_id)
        start, end = edit.start_line, edit.end_line
        if (not src or edit.evidence_id not in cited or src.commit_sha != row.commit_sha
                or not src.start_line <= start <= end <= src.end_line
                or edit.original == edit.replacement or "\x00" in edit.replacement
                or any(c.file_path == src.file_path and start <= c.end_line and end >= c.start_line
                       for c in verified)):
            run.warnings.append("An invalid or overlapping change was omitted.")
            continue
        region = read(run.settings, row, src.file_path, start, end)
        if not region or region.content != edit.original or region.commit_sha != src.commit_sha:
            run.warnings.append("A change was omitted because the original source did not match.")
            continue
        old, new = edit.original.splitlines(True), edit.replacement.splitlines(True)
        lines = list(unified_diff(old, new, f"a/{src.file_path}", f"b/{src.file_path}", n=max(len(old), len(new))))
        # This diff describes one exact region in the original file.
        lines[2] = f"@@ -{start},{len(old)} +{start if new else start - 1},{len(new)} @@\n"
        diff = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
        verified.append(Change(commit_sha=src.commit_sha, file_path=src.file_path, diff=diff,
                               **edit.model_dump(exclude={"evidence_id"})))
    return verified
