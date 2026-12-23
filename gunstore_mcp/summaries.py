"""Short tool descriptions on tools/list; the full docstring on demand (tool_help).

Clients load every tool description into the model's context on connect, and this
server has close to two hundred tools. A tool's argument details and refusal rules
matter only when it is about to be called, so tools/list carries the docstring's
first paragraph and tool_help returns the whole docstring. A tool whose docstring
has more than one paragraph gets MORE_MARK on its summary.

Rule for docstrings: the first paragraph says what the tool does and when to use
it, in at most SUMMARY_MAX characters (tests/test_summaries.py enforces it).
Arguments, edge cases and refusals go in later paragraphs."""
from __future__ import annotations

import inspect
from typing import Any

SUMMARY_MAX = 600
MORE_MARK = " [more: tool_help]"

# tool name -> full docstring, for the tools this process registered. Reset by
# register_tools, so a test that builds several surfaces sees only the last one.
FULL_DOCS: dict[str, str] = {}
# tool name -> its function, for run_steps (steps.py). Same lifetime.
TOOLS: dict[str, Any] = {}


def split(doc: str | None) -> tuple[str, str]:
    """(summary, full) for a docstring."""
    full = inspect.cleandoc(doc or "")
    first, _, rest = full.partition("\n\n")
    first = " ".join(first.split())
    return (first + MORE_MARK if rest.strip() else first), full


def strip_titles(schema: Any) -> Any:
    """A JSON schema without its "title" keywords. Pydantic titles every argument with
    its own name re-cased ("cr_license" -> "Cr License"), which only repeats the name.
    A property that is itself called "title" stays: only the keyword goes."""
    if isinstance(schema, list):
        return [strip_titles(v) for v in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: ({name: strip_titles(sub) for name, sub in v.items()}
                if k in ("properties", "$defs") and isinstance(v, dict) else strip_titles(v))
            for k, v in schema.items() if k != "title"}


def compact_schemas(mcp: Any) -> None:
    """Strip the titles from every registered tool's input schema (what tools/list
    shows). Arguments are still validated against the function signature."""
    for tool in mcp._tool_manager.list_tools():
        tool.parameters = strip_titles(tool.parameters)


class SummarizedMCP:
    """Registration wrapper: the tool's description becomes its summary and its full
    docstring is kept for tool_help. Sits innermost (FilteredMCP outside it), so a
    tool the cpa allowlist skips is never recorded."""

    def __init__(self, mcp: Any) -> None:
        self._mcp = mcp

    def tool(self, *args, **kwargs):
        def deco(fn):
            summary, full = split(fn.__doc__)
            FULL_DOCS[fn.__name__] = full
            TOOLS[fn.__name__] = fn
            return self._mcp.tool(*args, description=summary, **kwargs)(fn)

        return deco
