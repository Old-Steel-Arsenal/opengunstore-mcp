"""Skills over MCP (extension io.modelcontextprotocol/skills): the POS workflows this
server's tools carry out, served to the client as Agent Skills.

Each skill is a directory under skill_files/ holding a SKILL.md (and optionally
supporting files). Every file is a resource at skill://<name>/<path>; skills/list
and skills/get return each skill's frontmatter and its complete file manifest
(SHA-256 digest and size per file), which the client verifies on every read.

The skills ship with this package, so every store's connector serves the same text:
nothing in them may be specific to one store. Frontmatter is kept to plain
`key: value` lines (see `frontmatter`); tests/test_skills.py enforces it."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

IDENTIFIER = "io.modelcontextprotocol/skills"
ROOT = Path(__file__).with_name("skill_files")
# How long a client may treat a listing or an entry as current. The skills change
# only with a new build of this server.
_CACHE = {"resultType": "complete", "ttlMs": 300_000, "cacheScope": "public"}


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between the opening and closing `---` of a SKILL.md.

    Not a YAML parser: our skills keep to plain one-line scalars, which read the
    same in YAML, so the host's own parse matches this one field for field."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("SKILL.md must begin with a --- frontmatter block.")
    fields = {}
    for line in lines[1:lines.index("---", 1)]:
        key, sep, value = line.partition(": ")
        if not sep or not key or not value:
            raise ValueError(f"Frontmatter line is not `key: value`: {line!r}")
        fields[key] = value
    return fields


@dataclass(frozen=True)
class Skill:
    name: str
    frontmatter: dict[str, str]
    files: dict[str, bytes]  # resource URI -> raw bytes

    @property
    def uri(self) -> str:
        return f"skill://{self.name}/SKILL.md"

    def entry(self) -> dict[str, Any]:
        return {"uri": self.uri, "frontmatter": self.frontmatter, "resources": [
            {"uri": uri, "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}
            for uri, data in sorted(self.files.items())]}


def load(root: Path = ROOT) -> list[Skill]:
    """Every skill directory under `root`, its frontmatter checked against its name."""
    skills = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        directory = skill_md.parent
        fields = frontmatter(skill_md.read_text(encoding="utf-8"))
        if fields.get("name") != directory.name or not fields.get("description"):
            raise ValueError(f"{skill_md}: frontmatter needs name: {directory.name} and a description.")
        files = {f"skill://{directory.name}/{p.relative_to(directory).as_posix()}": p.read_bytes()
                 for p in sorted(directory.rglob("*")) if p.is_file()}
        for uri, data in files.items():
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                # lazy: text only; serve a binary file as a blob resource when one is needed.
                raise ValueError(f"{uri}: skill files must be UTF-8 text.") from None
        skills.append(Skill(directory.name, fields, files))
    return skills


class GetSkillParams(RequestParams):
    uri: str


class SkillsExtension(Extension):
    identifier = IDENTIFIER

    def __init__(self, skills: list[Skill] | None = None) -> None:
        self.skills = {s.uri: s for s in (load() if skills is None else skills)}

    def resources(self):
        out = []
        for skill in self.skills.values():
            for uri, data in skill.files.items():
                is_main = uri == skill.uri
                out.append(ResourceBinding(TextResource(
                    uri=uri, text=data.decode("utf-8"),
                    mime_type="text/markdown" if uri.endswith(".md") else "text/plain",
                    name=skill.name if is_main else uri.rsplit("/", 1)[-1],
                    description=skill.frontmatter["description"] if is_main else None)))
        return out

    def methods(self):
        return (MethodBinding("skills/list", PaginatedRequestParams, self._list),
                MethodBinding("skills/get", GetSkillParams, self._get))

    async def _list(self, ctx, params) -> dict[str, Any]:
        # lazy: one page; a handful of skills never needs a cursor.
        return {"skills": [s.entry() for s in self.skills.values()], **_CACHE}

    async def _get(self, ctx, params: GetSkillParams) -> dict[str, Any]:
        skill = self.skills.get(params.uri)
        if skill is None:
            raise MCPError(INVALID_PARAMS, f"No skill is served at {params.uri}")
        return {"skill": skill.entry(), **_CACHE}
