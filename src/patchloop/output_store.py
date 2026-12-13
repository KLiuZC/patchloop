"""Per-run storage for tool output and bounded reads into the model context."""

from itertools import islice
import os
from pathlib import Path
import re
import stat
import uuid

from .tools import MAX_OUTPUT_CHARS


MAX_READ_LINES = 200
READ_CHARS = MAX_OUTPUT_CHARS - 250
_TEST_COMMAND = re.compile(r"\b(?:pytest|py\.test|unittest)\b")
_TEST_ERROR = re.compile(r"^\s*(?:E\s{2,}\S|FAILED\s|ERROR\s)")
_TEST_SUMMARY = re.compile(r"(?m)^={2,}.*(?:test session starts|short test summary info).*={2,}$")


class OutputStore:
    def __init__(self, trajectory_dir: Path):
        self.path = trajectory_dir / f"outputs-{uuid.uuid4().hex}"
        self._outputs: dict[str, dict] = {}

    def save(self, output: str) -> dict:
        if not self._outputs:
            self.path.mkdir(mode=0o700)
        output_id = "out-" + uuid.uuid4().hex
        file = self.path / f"{output_id}.txt"
        data = output.encode("utf-8")
        with file.open("xb") as stream:
            stream.write(data)
        metadata = {
            "output_id": output_id,
            "output_path": f"{self.path.name}/{file.name}",
            "lines": data.count(b"\n") + int(bool(data) and not data.endswith(b"\n")),
            "bytes": len(data),
        }
        self._outputs[output_id] = metadata
        return metadata

    def read(self, output_id: str, start_line: int, end_line: int, start_column: int = 1) -> dict:
        metadata = self._outputs.get(output_id)
        if metadata is None:
            return {"error_code": "unknown_output", "output": "unknown output_id for this run"}
        if (
            not 1 <= start_line <= end_line <= metadata["lines"]
            or end_line - start_line + 1 > MAX_READ_LINES
            or start_column < 1
            or (start_column != 1 and start_line != end_line)
        ):
            return {
                "error_code": "invalid_range",
                "output": f"request up to {MAX_READ_LINES} lines within 1–{metadata['lines']}; "
                "use start_column only for a single line",
            }

        try:
            directory = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(f"{output_id}.txt", flags, dir_fd=directory)
                with os.fdopen(fd, encoding="utf-8", newline="\n") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise OSError("output is not a regular file")
                    return _read_window(stream, start_line, end_line, start_column)
            finally:
                os.close(directory)
        except (OSError, UnicodeError):
            return {"error_code": "output_unavailable", "output": "saved output could not be read"}


def _read_window(stream, start, end, column):
    pieces = []
    remaining = READ_CHARS
    full_lines = 0
    continuation = ""
    for number, line in enumerate(islice(stream, start - 1, end), start):
        offset = column - 1 if number == start else 0
        if offset >= len(line):
            return {"error_code": "invalid_range", "output": f"column is outside line {number}"}
        piece = line[offset : offset + remaining]
        pieces.append(piece)
        remaining -= len(piece)
        if offset + len(piece) < len(line):
            continuation = f"\n[Continue at line {number}, start_column {offset + len(piece) + 1}.]"
            break
        full_lines += 1
        if remaining == 0 and number < end:
            continuation = f"\n[Continue at line {number + 1}.]"
            break
    if not pieces or (not continuation and full_lines != end - start + 1):
        return {"error_code": "output_unavailable", "output": "saved output ended unexpectedly"}
    content = "".join(pieces)
    return {
        "output": f"[Output from line {start}, column {column}]\n{content}{continuation}",
        "lines_read": full_lines,
        "bytes_read": len(content.encode("utf-8")),
    }


def summarize_output(output: str, metadata: dict, command: str = "") -> str:
    notice = (
        f"\n[Saved full output as {metadata['output_id']} ({metadata['lines']} lines, "
        f"{metadata['bytes']} bytes). Use read_output for omitted lines.]\n"
    )
    budget = MAX_OUTPUT_CHARS - len(notice)
    is_test = _TEST_COMMAND.search(command) or _TEST_SUMMARY.search(output)
    head = budget // (4 if is_test else 2)
    tail = budget - head
    error_excerpt = ""
    if is_test:
        for line in output[head:-tail].split("\n"):
            if _TEST_ERROR.match(line):
                error_excerpt = "[Test error excerpt]\n" + line[:400] + "\n"
                tail -= len(error_excerpt)
                break
    return output[:head] + notice + error_excerpt + output[-tail:]
