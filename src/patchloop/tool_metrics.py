"""Offline A1 metrics for append-only agent trajectories."""

import ast
from collections import Counter
from collections.abc import Iterable
import json
from pathlib import Path
import posixpath
import re

from .command_policy import (
    MAX_COMMAND_BYTES,
    PolicyContext,
    _Assessment,
    _options,
    _parse_shell,
    _value,
)


_OUTSIDE_RULES = {"filesystem_search", "extra_project_source", "evaluation_material"}
_LEGACY_FAILURE = re.compile(r"\n\[(?:exit code -?\d+|command timed out after \d+s)\]\Z")


def _absolute(path, cwd):
    if posixpath.isabs(path) or cwd is not None:
        return posixpath.normpath(posixpath.join(cwd or "/", path))
    return None


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


class _ShellPaths(_Assessment):
    """Reuse the command policy's literal path and working-directory analysis."""

    def __init__(self, context):
        super().__init__(context)
        self.outside = False
        self.views = set()
        self.edits = set()

    def path(self, value, cwd, recursive=False, write_only=False):
        self.observe(value, cwd, "edit" if write_only else None)

    def observe(self, value, cwd, kind=None):
        if value in {"-", "/dev/null"} or any(char in value for char in "*?["):
            return
        path = _absolute(value, cwd)
        if path is None:
            return
        if not _inside(path, self.context.repository_root):
            self.outside = True
        elif kind == "view":
            self.views.add(path)
        elif kind == "edit":
            self.edits.add(path)

    def read_path(self, name, path, cwd, recursive):
        self.observe(path, cwd, "view" if name in {"cat", "head", "tail", "sed"} else None)

    def walk(self, node, cwd):
        if node.type == "redirected_statement":
            body = node.child_by_field_name("body")
            if body and body.type == "command":
                name = body.child_by_field_name("name")
                name = posixpath.basename(_value(name) or "") if name else ""
                if _is_python(name) or name == "apply_patch":
                    for redirect in node.children_by_field_name("redirect"):
                        text = next(
                            (n for n in redirect.named_children if n.type == "heredoc_body"), None
                        )
                        if text and _is_python(name):
                            self.python_paths(text.text.decode(), cwd)
                        elif text:
                            for path in re.findall(
                                r"(?m)^\*\*\* (?:Update|Add|Delete) File: (.+)$", text.text.decode()
                            ):
                                self.observe(path, cwd, "edit")
        return super().walk(node, cwd)

    def simple(self, node, cwd):
        name_node = node.child_by_field_name("name")
        name = posixpath.basename(_value(name_node) or "") if name_node else ""
        args = [_value(child) for child in node.children_by_field_name("argument")]
        if any(value is None for value in args):
            return super().simple(node, cwd)
        if _is_python(name) and len(args) >= 2 and args[0] == "-c":
            self.python_paths(args[1], cwd)
        elif name in {"rg", "ls", "tee"}:
            parsed = _options(
                args,
                set("nliFUSqRahlA") | {"files", "hidden", "no-ignore"},
                {"g", "glob", "e", "regexp", "m", "max-count", "C", "context", "t", "type"},
            )
            if parsed:
                paths, options = parsed
                if name == "rg" and not {"files", "e", "regexp"}.intersection(options):
                    paths = paths[1:]
                for path in paths:
                    self.observe(path, cwd, "edit" if name == "tee" else None)
        elif name == "sed" and len(args) >= 3 and args[0] in {"-i", "--in-place"}:
            for path in args[2:]:
                self.observe(path, cwd, "edit")
        elif (
            name in {"cp", "mv"} and len(args) == 2 and all(not arg.startswith("-") for arg in args)
        ):
            self.observe(args[0], cwd, "edit" if name == "mv" else None)
            self.observe(args[1], cwd, "edit")
        return super().simple(node, cwd)

    def python_paths(self, source, cwd):
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return
        variables = {}

        def literal_path(node):
            if isinstance(node, ast.Name):
                return variables.get(node.id)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "Path" and len(node.args) == 1:
                    return literal_path(node.args[0])
            return None

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                path = literal_path(node.value)
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        variables[target.id] = path
            elif isinstance(node, ast.Call):
                action, path = None, None
                if isinstance(node.func, ast.Attribute):
                    action = {
                        "write_text": "edit",
                        "write_bytes": "edit",
                        "read_text": "view",
                        "read_bytes": "view",
                    }.get(node.func.attr)
                    if action is None:
                        continue
                    path = literal_path(node.func.value)
                elif isinstance(node.func, ast.Name) and node.func.id == "open" and node.args:
                    path = literal_path(node.args[0])
                    mode = node.args[1] if len(node.args) > 1 else None
                    mode = next((kw.value for kw in node.keywords if kw.arg == "mode"), mode)
                    mode = mode.value if isinstance(mode, ast.Constant) else ""
                    if isinstance(mode, str) and any(char in mode for char in "wax+"):
                        action = "edit"
                if path is not None:
                    self.observe(path, cwd, action)


def _is_python(name):
    return bool(re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", posixpath.basename(name)))


def _shell_paths(command, context):
    paths = _ShellPaths(context)
    source = command.encode("utf-8", errors="replace")
    if len(source) <= MAX_COMMAND_BYTES:
        root, _ = _parse_shell(source)
        if root is not None:
            paths.walk(root, context.cwd)
    return paths


def _arguments(tool):
    try:
        parsed = json.loads(tool.get("arguments", ""))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _shell_succeeded(tool, blocked):
    output = tool.get("output", "")
    return (
        not blocked
        and not tool.get("error_code")
        and not tool.get("timed_out")
        and tool.get("exit_code", 0) == 0
        and not output.startswith("Command blocked [")
        and not _LEGACY_FAILURE.search(output)
    )


def summarize_tool_metrics(trajectory: Path, target_files: Iterable[str] = ()) -> dict:
    """Summarize one JSONL run. Target paths are relative to the recorded workdir."""
    failures = Counter(no_match=0, multiple_matches=0, syntax_rollback=0)
    totals = dict(
        edit_attempts=0,
        first_edit_turn=None,
        first_successful_edit_turn=None,
        first_target_view_turn=None,
        offloaded_outputs=0,
        offloaded_lines=0,
        offloaded_bytes=0,
        output_read_calls=0,
        output_read_failures=0,
        output_lines_read=0,
        output_bytes_read=0,
    )
    outside, blocked = set(), set()
    context = None
    targets = set()

    def first(metric, turn, observed):
        if observed and (totals[metric] is None or turn < totals[metric]):
            totals[metric] = turn

    with Path(trajectory).open(encoding="utf-8") as stream:
        events = (json.loads(line) for line in stream if line.strip())
        for event in events:
            kind = event["type"]
            if kind == "meta" and (cwd := event.get("workdir")) and posixpath.isabs(cwd):
                policy = event.get("command_policy", {}).get("context", {})
                context = PolicyContext(policy.get("repository_root", cwd), cwd)
                targets = {_absolute(target, context.cwd) for target in target_files}
            elif kind == "command_policy":
                key = (event["turn"], event["tool_call_id"])
                if _OUTSIDE_RULES.intersection(event["rule_ids"]):
                    outside.add(key)
                if event["action"] == "block":
                    blocked.add(key)
            elif kind == "turn":
                turn = event["turn"]
                for tool in event.get("tools", []):
                    key = (turn, tool["id"])
                    error = tool.get("error_code")
                    if error == "outside_workspace":
                        outside.add(key)
                    if tool["name"] == "edit_file":
                        totals["edit_attempts"] += 1
                        first("first_edit_turn", turn, True)
                        first("first_successful_edit_turn", turn, tool.get("changed") is True)
                        if error:
                            failures[error] += 1
                    elif tool["name"] == "view_file" and not error and context and tool.get("path"):
                        first(
                            "first_target_view_turn",
                            turn,
                            _absolute(tool["path"], context.cwd) in targets,
                        )
                    elif tool["name"] == "bash" and context:
                        args = _arguments(tool)
                        command = args.get("cmd", args.get("command"))
                        if isinstance(command, str):
                            paths = _shell_paths(command, context)
                            if paths.outside:
                                outside.add(key)
                            first("first_edit_turn", turn, paths.edits)
                            if _shell_succeeded(tool, key in blocked):
                                first("first_successful_edit_turn", turn, paths.edits)
                                first("first_target_view_turn", turn, paths.views & targets)
            elif kind == "output_offloaded":
                totals["offloaded_outputs"] += 1
                totals["offloaded_lines"] += event["lines"]
                totals["offloaded_bytes"] += event["bytes"]
            elif kind == "output_read":
                totals["output_read_calls"] += 1
                totals["output_read_failures"] += int(bool(event.get("error_code")))
                totals["output_lines_read"] += event.get("lines_read", 0)
                totals["output_bytes_read"] += event.get("bytes_read", 0)
    count = sum(failures.values())
    return {
        **totals,
        "edit_failures": count,
        "edit_failures_by_reason": dict(sorted(failures.items())),
        "edit_failure_rate": count / totals["edit_attempts"] if totals["edit_attempts"] else None,
        "outside_workspace_attempts": len(outside),
    }
