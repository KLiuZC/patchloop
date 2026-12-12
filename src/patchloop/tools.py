MAX_OUTPUT_CHARS = 4000

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": (
            "Run a shell command in the working directory and return its stdout and stderr. "
            "Long output is truncated in the middle."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "The command to run."},
            },
            "required": ["cmd"],
        },
    },
}

TOOLS = [BASH_TOOL]

FINISH_TOOL = {
    "type": "function",
    "function": {
        "name": "finish",
        "description": (
            "Submit the current repository changes and end the task. Call this tool alone, "
            "after completing the work. Summarize the changes and any tests actually run. "
            "Submitting does not mean the patch has passed evaluation."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "minLength": 1,
                    "description": "A brief, non-empty task summary.",
                },
            },
            "required": ["summary"],
            "additionalProperties": False,
        },
    },
}


def truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    omitted = len(text) - 2 * half
    return f"{text[:half]}\n...[{omitted} chars omitted]...\n{text[-half:]}"


def bash(cmd: str, runner, timeout: int = 60) -> str:
    return truncate(runner.run(cmd, timeout)) or "[no output]"


TOOL_MODES = ("bash", "structured")


def validate_tool_mode(tool_mode: str, evaluation_mode: str = "agent") -> None:
    if tool_mode not in TOOL_MODES:
        raise ValueError("--tool-mode must be bash or structured")
    if tool_mode == "structured" and evaluation_mode != "agent":
        raise ValueError("--tool-mode structured requires --mode agent")


def _function(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_PATH = {
    "type": "string",
    "minLength": 1,
    "maxLength": 4096,
    "description": "Path relative to the working directory or absolute within it.",
}
_LINE = {"type": "integer", "minimum": 1, "maximum": 2**31 - 1}
_GLOB = {
    "type": "string",
    "minLength": 1,
    "maxLength": 4096,
    "description": "Repository-relative glob. A pattern without a slash matches basenames.",
}
_MAX_MATCHES = {
    "type": "integer",
    "minimum": 1,
    "maximum": 200,
    "default": 50,
    "description": "Maximum number of matching entries.",
}

READ_OUTPUT_TOOL = _function(
    "read_output",
    "Read an inclusive line range from a long tool output saved during this run. "
    "For a very long single line, use start_column to continue from the offset in the response.",
    {
        "output_id": {"type": "string", "pattern": "^out-[0-9a-f]{32}$"},
        "start_line": {**_LINE, "description": "First line (one-based and inclusive)."},
        "end_line": {**_LINE, "description": "Last line (inclusive), at most 200 lines per call."},
        "start_column": {
            **_LINE,
            "description": "Optional one-based character offset on a single line.",
        },
    },
    ["output_id", "start_line", "end_line"],
)

STRUCTURED_TOOLS = [
    _function(
        "view_file",
        "View numbered lines from a text file, up to 200 lines per call.",
        {
            "path": _PATH,
            "start_line": {**_LINE, "default": 1, "description": "First line (inclusive)."},
            "end_line": {
                **_LINE,
                "description": "Last line (inclusive). Defaults to the next 100 lines.",
            },
        },
        ["path"],
    ),
    _function(
        "search_code",
        "Search workspace text files for a literal string or Python regular expression, one line at a time.",
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 4096},
            "regex": {"type": "boolean", "default": False},
            "path": {**_PATH, "default": "."},
            "glob": _GLOB,
            "max_matches": _MAX_MATCHES,
        },
        ["query"],
    ),
    _function(
        "find_symbol",
        "Find Python function, class, or method definitions. Return paths, line numbers, and signatures.",
        {
            "symbol": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Simple name or dotted qualified name, such as Parser.parse.",
            },
            "path": {**_PATH, "default": "."},
            "glob": _GLOB,
            "max_matches": _MAX_MATCHES,
        },
        ["symbol"],
    ),
    _function(
        "edit_file",
        "Replace one exact, unique string in an existing text file. "
        "Python syntax errors leave the original file intact.",
        {
            "path": _PATH,
            "old_str": {"type": "string", "minLength": 1, "maxLength": 2 * 1024 * 1024},
            "new_str": {"type": "string", "maxLength": 2 * 1024 * 1024},
        },
        ["path", "old_str", "new_str"],
    ),
    READ_OUTPUT_TOOL,
]
_STRUCTURED_PARAMETERS = {
    tool["function"]["name"]: tool["function"]["parameters"] for tool in STRUCTURED_TOOLS
}

STRUCTURED_BASH_TOOL = {
    **BASH_TOOL,
    "function": {
        **BASH_TOOL["function"],
        "description": "Run a shell command and return combined stdout and stderr. "
        "Long outputs are saved for read_output.",
    },
}


def structured_arguments(name: str, raw: str) -> dict:
    import json
    import re

    schema = _STRUCTURED_PARAMETERS[name]
    try:
        arguments = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("expected a JSON object") from exc
    if not isinstance(arguments, dict):
        raise ValueError("expected a JSON object")
    properties = schema["properties"]
    if arguments.keys() - properties.keys():
        raise ValueError(
            "unexpected fields: " + ", ".join(sorted(arguments.keys() - properties.keys()))
        )
    if set(schema["required"]) - arguments.keys():
        raise ValueError("required fields: " + ", ".join(schema["required"]))
    types = {"string": str, "integer": int, "boolean": bool}
    for key, value in arguments.items():
        field = properties[key]
        if type(value) is not types[field["type"]]:
            raise ValueError(f"{key} must be a {field['type']}")
        if isinstance(value, str):
            if "\0" in value or not field.get("minLength", 0) <= len(value) <= field.get(
                "maxLength", 4096
            ):
                raise ValueError(f"{key} has an invalid length or contains a NUL byte")
            if "pattern" in field and not re.fullmatch(field["pattern"], value):
                raise ValueError(f"{key} has an invalid format")
        if type(value) is int and not field["minimum"] <= value <= field["maximum"]:
            raise ValueError(f"{key} must be between {field['minimum']} and {field['maximum']}")
    return arguments
