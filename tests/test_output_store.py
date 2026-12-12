from patchloop.output_store import OutputStore, READ_CHARS, summarize_output
from patchloop.tools import MAX_OUTPUT_CHARS


def test_store_persists_full_utf8_and_reads_exact_line_ranges(tmp_path):
    store = OutputStore(tmp_path)
    output = "第一行\nsecond\r\nthird\nlast"
    meta = store.save(output)
    file = tmp_path / meta["output_path"]
    assert file.read_bytes() == output.encode()
    assert meta["lines"] == 4 and meta["bytes"] == len(output.encode())
    assert store.path.stat().st_mode & 0o777 == 0o700
    assert store.read(meta["output_id"], 2, 3) == {
        "output": "[Output from line 2, column 1]\nsecond\r\nthird\n",
        "lines_read": 2,
        "bytes_read": len(b"second\r\nthird\n"),
    }
    assert store.read(meta["output_id"], 4, 4)["output"].endswith("\nlast")
    assert store.read(meta["output_id"], 4, 5)["error_code"] == "invalid_range"
    assert store.read(meta["output_id"], 0, 1)["error_code"] == "invalid_range"
    assert store.read(meta["output_id"], 3, 2)["error_code"] == "invalid_range"
    assert store.read(meta["output_id"], 3, 4, start_column=2)["error_code"] == "invalid_range"


def test_output_read_limits_and_resumes_inside_a_long_line(tmp_path):
    store = OutputStore(tmp_path)
    line = "长" * (READ_CHARS + 10)
    output_id = store.save("head\n" + line + "\n" + "tail\n" * 201)["output_id"]
    assert store.read(output_id, 1, 201)["error_code"] == "invalid_range"
    first = store.read(output_id, 1, 3)
    assert f"line 2, start_column {READ_CHARS - len('head')}" in first["output"]
    assert first["lines_read"] == 1 and len(first["output"]) <= MAX_OUTPUT_CHARS
    rest = store.read(output_id, 2, 2, start_column=READ_CHARS - len("head"))
    assert rest["output"].split("\n", 1)[1] == line[READ_CHARS - len("head") - 1 :] + "\n"
    assert rest["lines_read"] == 1
    assert store.read(output_id, 2, 2, start_column=len(line) + 2)["error_code"] == "invalid_range"


def test_read_only_accepts_outputs_written_by_this_store_and_rejects_symlinks(tmp_path):
    first, second = OutputStore(tmp_path), OutputStore(tmp_path)
    first_id = first.save("secret")["output_id"]
    second_meta = second.save("visible")
    second_id = second_meta["output_id"]
    assert second.read(first_id, 1, 1)["error_code"] == "unknown_output"
    assert second.read("../../secret", 1, 1)["error_code"] == "unknown_output"

    file = tmp_path / second_meta["output_path"]
    file.unlink()
    file.symlink_to(first.path / f"{first_id}.txt")
    assert second.read(second_id, 1, 1)["error_code"] == "output_unavailable"
    file.unlink()
    second.path.rmdir()
    second.path.symlink_to(first.path, target_is_directory=True)
    assert second.read(second_id, 1, 1)["error_code"] == "output_unavailable"


def test_pytest_summary_preserves_failure_tail_and_an_error_excerpt(tmp_path):
    output = (
        "header\n"
        + "unimportant prelude\n" * 150
        + "E    AssertionError: actionable detail\n"
        + "more unimportant output\n" * 200
        + "=== short test summary info ===\nFAILED tests/test_core.py::test_invariant\n"
    )
    meta = OutputStore(tmp_path).save(output)
    summary = summarize_output(output, meta, "python -m pytest")
    assert len(summary) == MAX_OUTPUT_CHARS
    assert summary.startswith("header\n")
    assert summary.endswith("FAILED tests/test_core.py::test_invariant\n")
    assert "AssertionError: actionable detail" in summary
    assert meta["output_id"] in summary and f"{meta['lines']} lines" in summary
