import json

from typer.testing import CliRunner

from patchloop.cli import app
from patchloop.tool_metrics import summarize_tool_metrics


def test_metrics_extract_supported_legacy_shell_operations_and_policy_denials(tmp_path):
    trajectory = tmp_path / "legacy.jsonl"
    calls = [
        ("cat missing.py", "\n[exit code 1]"),
        ("cd src && sed -n '1,6p' math_ops.py", "contents"),
        ("grep -R value outside || cat /tmp/file", "contents"),
        ("rg -n --glob '*.py' value /elsewhere", "Command blocked [filesystem_search]"),
        ("printf new > src/math_ops.py", "\n[exit code 1]"),
        (
            "python - <<'PY'\nfrom pathlib import Path\np = Path('src/math_ops.py')\n"
            "p.write_text('new')\nPY\n",
            "[no output]",
        ),
    ]
    rows = [
        {"type": "meta", "workdir": "/work"},
        {
            "type": "command_policy",
            "turn": 4,
            "tool_call_id": "4",
            "rule_ids": ["filesystem_search"],
            "action": "block",
        },
        *[
            {
                "type": "turn",
                "turn": i,
                "tools": [
                    {
                        "id": str(i),
                        "name": "bash",
                        "arguments": json.dumps({"cmd": cmd}),
                        "output": output,
                    }
                ],
            }
            for i, (cmd, output) in enumerate(calls, 1)
        ],
        {"type": "result", "turns": len(calls)},
    ]
    trajectory.write_text("".join(json.dumps(row) + "\n" for row in rows))
    metrics = summarize_tool_metrics(trajectory, ["src/math_ops.py", "missing.py"])
    assert metrics["first_target_view_turn"] == 2
    assert metrics["first_edit_turn"] == 5
    assert metrics["first_successful_edit_turn"] == 6
    assert metrics["outside_workspace_attempts"] == 2
    assert metrics["edit_failure_rate"] is None and metrics["edit_attempts"] == 0
    assert metrics["offloaded_outputs"] == metrics["output_read_calls"] == 0

    result = CliRunner().invoke(
        app,
        [
            "tool-metrics",
            str(trajectory),
            "--target-file",
            "src/math_ops.py",
            "--target-file",
            "missing.py",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == metrics
