"""Skills over MCP (extension io.modelcontextprotocol/skills): the POS workflows this
server's tools carry out, served to the client as Agent Skills.

The skills live in the POS, not here: every installed app (core or an extension) ships
its own in `<app>/connector_skills/<name>/SKILL.md`, and the POS lists the ones of the
apps switched on in that store (ffl_core.api.connector_skills). So a store's AI knows an
extension's workflows where it is installed, and a skill changes with a POS release, not
a connector release. skills/list, skills/get and every skill://<app>/<path> read are
answered by the POS as the signed-in user; the manifest carries a SHA-256 digest and size
per file, which the client verifies on every read.

The skills name this server's tools; tests/test_skills.py checks a POS checkout's skills
against the tool surface."""
from __future__ import annotations

import base64
from typing import Any
from urllib.parse import quote

import anyio.to_thread
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

from .frappe_client import FrappeAPIError, get_client

IDENTIFIER = "io.modelcontextprotocol/skills"
TEMPLATE = "skill://{app}/{+path}"
_API = "ffl_core.api.connector_skills."


def _call(method: str, **params) -> dict[str, Any]:
    try:
        return get_client().get_method(_API + method, params)
    except FrappeAPIError as e:
        if e.status in (404, 417):  # DoesNotExistError / ValidationError
            raise MCPError(INVALID_PARAMS, str(e)) from None
        raise


class GetSkillParams(RequestParams):
    uri: str


class SkillsExtension(Extension):
    identifier = IDENTIFIER

    def methods(self):
        return (MethodBinding("skills/list", PaginatedRequestParams, self._list),
                MethodBinding("skills/get", GetSkillParams, self._get))

    async def _list(self, ctx, params) -> dict[str, Any]:
        cursor = getattr(params, "cursor", None)
        return await anyio.to_thread.run_sync(lambda: _call("list_skills", cursor=cursor))

    async def _get(self, ctx, params: GetSkillParams) -> dict[str, Any]:
        return await anyio.to_thread.run_sync(lambda: _call("get_skill", uri=params.uri))


def read_file(app: str, path: str) -> str | bytes:
    """One skill file, by its skill://<app>/<path> URI (registered as a resource template)."""
    uri = f"skill://{app}/{quote(path, safe='/')}"
    content = _call("read_skill_file", uri=uri)["contents"][0]
    return content["text"] if "text" in content else base64.b64decode(content["blob"])


def register(mcp) -> None:
    """Serve skills on `mcp`: the skills/* methods ride on the extension passed at build;
    the files are read through this template."""
    # lazy: one MIME type for every file; skills today are markdown only. Serve each
    # file's own type (the POS returns it) with a custom template when one is not.
    mcp.resource(TEMPLATE, name="skill-file", mime_type="text/markdown")(read_file)
