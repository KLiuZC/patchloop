"""Standalone file operations executed by the workspace's Python interpreter."""

import ast
from contextlib import contextmanager
from fnmatch import fnmatchcase
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tokenize
import uuid


MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_VIEW_LINES = 200
MAX_MATCHES = 200
DEFAULT_MATCHES = 50
SKIP_DIRECTORIES = {".git", ".venv", "__pycache__", "node_modules"}


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _reserved(path, excluded):
    parts = tuple(part.casefold() for part in path.parts)
    return ".git" in parts or any(parts[: len(item)] == item for item in excluded)


def _relative(root, path, excluded):
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise ToolError("outside_workspace", "path is outside the working directory") from None
    if _reserved(relative, excluded):
        raise ToolError("protected_path", "path is reserved for repository or run metadata")
    return relative


def _resolve(root, path, excluded, workdir):
    candidate = root / path
    logical = Path(os.path.abspath(str(candidate)))
    if workdir != root and Path(path).is_absolute():
        try:
            logical = root / logical.relative_to(workdir)
        except ValueError:
            pass
    _relative(root, logical, excluded)
    return _relative(root, candidate.resolve(), excluded)


@contextmanager
def _parent_fd(root, path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(str(root), flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def _read(directory, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
        raise ToolError("not_file", "expected a regular file")
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ToolError("not_file", "expected a regular file")
        if info.st_size > MAX_FILE_BYTES:
            raise ToolError(
                "file_too_large", "files are limited to {} bytes".format(MAX_FILE_BYTES)
            )
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ToolError("file_too_large", "file exceeded the size limit while reading")
    if b"\0" in data:
        raise ToolError("binary_file", "file contains binary data")
    try:
        encoding = (
            tokenize.detect_encoding(io.BytesIO(data).readline)[0]
            if Path(name).suffix in {".py", ".pyi"}
            else "utf-8"
        )
        return data.decode(encoding), encoding, info
    except (UnicodeError, SyntaxError, LookupError):
        raise ToolError("binary_file", "file is not supported text") from None


def _read_path(root, path):
    with _parent_fd(root, path) as directory:
        return _read(directory, path.name)[0]


def _view(root, path, args):
    start = args.get("start_line", 1)
    end = args.get("end_line", start + 99)
    if end < start or end - start + 1 > MAX_VIEW_LINES:
        raise ToolError("invalid_range", "request an inclusive range of at most 200 lines")
    lines = list(io.StringIO(_read_path(root, path), newline=None))
    if not lines and start == 1:
        return "[empty file]"
    if start > len(lines):
        raise ToolError("invalid_range", "file has {} lines".format(len(lines)))
    return "\n".join(
        "{}: {}".format(i, line.rstrip("\n"))
        for i, line in enumerate(lines[start - 1 : end], start)
    )


def _matches_glob(path, pattern):
    if "/" not in pattern:
        return fnmatchcase(path.name, pattern)
    parts = path.parts
    patterns = PurePosixPath(pattern).parts
    # Keep the reachable positions in the path after each glob component.
    positions = {0}
    for item in patterns:
        if item == "**":
            positions = set(range(min(positions), len(parts) + 1)) if positions else set()
        else:
            positions = {i + 1 for i in positions if i < len(parts) and fnmatchcase(parts[i], item)}
    return len(parts) in positions


def _candidate_paths(root, scope, excluded):
    """Yield a deterministic stream of files for repository search backends."""
    if not (root / scope).is_dir():
        if not (root / scope).exists():
            raise ToolError("file_not_found", "search path does not exist")
        yield scope
        return
    for folder, directories, files in os.walk(str(root / scope), followlinks=False):
        relative = Path(folder).relative_to(root)
        directories[:] = sorted(
            name
            for name in directories
            if name.casefold() not in SKIP_DIRECTORIES
            and not _reserved(relative / name, excluded)
            and not (root / relative / name).is_symlink()
        )
        for name in sorted(files):
            path = relative / name
            if (
                not (name == ".env" or name.startswith(".env."))
                and not _reserved(path, excluded)
                and not (root / path).is_symlink()
            ):
                yield path


def lexical_matches(root, paths, query, use_regex):
    """Yield path, line number, and matching excerpt for each lexical hit."""
    if use_regex:
        try:
            pattern = re.compile(query)
        except re.error as exc:
            raise ToolError("invalid_regex", str(exc)) from None
    for path in paths:
        try:
            contents = _read_path(root, path)
        except (ToolError, OSError):
            continue
        for number, raw in enumerate(io.StringIO(contents, newline=None), 1):
            line = raw.rstrip("\n")
            if use_regex:
                match = pattern.search(line)
                index = match.start() if match else -1
            else:
                index = line.find(query)
            if index >= 0:
                start = max(index - 80, 0)
                end = start + 320
                excerpt = (
                    ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")
                )
                yield path, number, excerpt


def _format_matches(matches, limit, empty):
    lines = []
    for result in matches:
        if len(lines) == limit:
            lines.append("[match limit reached; narrow the path or query for more results]")
            break
        lines.append("{}:{}: {}".format(*result))
    return "\n".join(lines) or empty


def _signature(source_lines, node):
    start = node.lineno - 1
    lines = source_lines[start:]
    lines[0] = lines[0].lstrip()
    depth = 0
    for token in tokenize.generate_tokens(iter(lines).__next__):
        if token.type != tokenize.OP:
            continue
        if token.string == ":" and depth == 0:
            row, column = token.start
            return " ".join(line.strip() for line in [*lines[: row - 1], lines[row - 1][:column]])
        if token.string in {"(", "[", "{"}:
            depth += 1
        elif token.string in {")", "]", "}"}:
            depth -= 1
    return node.name


def _symbols(node, scope=()):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nested = (*scope, child.name)
            yield child, nested
            yield from _symbols(child, nested)
        else:
            yield from _symbols(child, scope)


def _find_symbols(root, paths, symbol):
    for path in paths:
        if path.suffix not in {".py", ".pyi"}:
            continue
        try:
            source = _read_path(root, path)
            tree = ast.parse(source, filename=str(path))
        except (ToolError, OSError, SyntaxError):
            continue
        lines = list(io.StringIO(source, newline=None))
        for node, scope in _symbols(tree):
            full_name = ".".join(scope)
            if symbol in {node.name, full_name}:
                yield path, node.lineno, "{} — {}".format(full_name, _signature(lines, node))


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _replace(directory, name, data, original):
    temp = ".patchloop-edit-" + uuid.uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(temp, flags, 0o600, dir_fd=directory), "wb") as stream:
        try:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), stat.S_IMODE(original.st_mode))
            if _stamp(os.stat(name, dir_fd=directory, follow_symlinks=False)) != _stamp(original):
                raise ToolError("file_changed", "file changed during the edit; view it and retry")
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def _edit(root, path, args):
    with _parent_fd(root, path) as directory:
        text, encoding, original = _read(directory, path.name)
        old = args["old_str"]
        position = text.find(old)
        if position < 0:
            raise ToolError("no_match", "old_str was not found in the file")
        if text.find(old, position + 1) >= 0:
            raise ToolError(
                "multiple_matches", "old_str matches more than once; include more context"
            )
        new = args["new_str"]
        if old == new:
            return False
        updated = (text[:position] + new + text[position + len(old) :]).encode(encoding)
        if len(updated) > MAX_FILE_BYTES:
            raise ToolError("file_too_large", "edited file would exceed the size limit")
        if {path.suffix, Path(args["path"]).suffix} & {".py", ".pyi"}:
            try:
                compile(updated, str(path), "exec", dont_inherit=True)
            except SyntaxError as exc:
                raise ToolError(
                    "syntax_rollback",
                    "edit rolled back: {} at line {}, column {}".format(
                        exc.msg, exc.lineno, exc.offset
                    ),
                ) from None
        _replace(directory, path.name, updated, original)
    return True


def execute(request):
    root = Path.cwd()
    args = request["arguments"]
    excluded = {
        tuple(part.casefold() for part in Path(item).parts) for item in request["excluded_paths"]
    }
    path = None
    try:
        workdir = Path(request.get("workdir", str(root)))
        path = _resolve(root, args.get("path", "."), excluded, workdir)
        boundary = request.get("policy_root")
        if boundary:
            _relative(Path(boundary).resolve(), root / path, ())
        name = request["name"]
        glob = args.get("glob")
        if glob and (glob.startswith("/") or ".." in glob.split("/")):
            raise ToolError("outside_workspace", "glob must stay within the working directory")
        if name == "view_file":
            result = {"output": _view(root, path, args)}
        elif name == "edit_file":
            changed = _edit(root, path, args)
            result = {
                "output": "Edited {}.".format(path) if changed else "No change.",
                "changed": changed,
            }
        else:
            candidates = _candidate_paths(root, path, excluded)
            if glob:
                candidates = (p for p in candidates if _matches_glob(p, glob))
            if name == "search_code":
                matches = lexical_matches(root, candidates, args["query"], args.get("regex", False))
                empty = "[no matches]"
            else:
                matches = _find_symbols(root, candidates, args["symbol"])
                empty = "[no Python definitions found]"
            result = {
                "output": _format_matches(matches, args.get("max_matches", DEFAULT_MATCHES), empty)
            }
    except ToolError as exc:
        result = {"output": str(exc), "error_code": exc.code}
    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
        result = {"output": str(exc), "error_code": "file_error"}
    if path is not None:
        result["path"] = path.as_posix()
    return result


if __name__ == "__main__":
    print(json.dumps(execute(json.load(sys.stdin))))
