"""The workflow skills this server serves (Skills over MCP, gunstore_mcp/skills.py).

The skills live in the POS (`apps/<app>/connector_skills/`). Content checks read them from a
POS checkout: OPENGUNSTORE_SKILL_DIRS lists folders of skills (os.pathsep-separated), else
the sibling checkout ../gunstore-pos or ../opengunstore. An extension repo runs the same
checks by pointing the variable at its own connector_skills folder."""
import asyncio
import base64
import hashlib
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client
from mcp.shared.exceptions import MCPError

from gunstore_mcp import server, skills
from gunstore_mcp.frappe_client import FrappeAPIError
from tests.test_remote import HTTP_ENV, _env, _Fresh

_REPO = Path(__file__).resolve().parents[1]


def _skill_dirs() -> list[Path]:
    if os.environ.get("OPENGUNSTORE_SKILL_DIRS"):
        return [Path(d) for d in os.environ["OPENGUNSTORE_SKILL_DIRS"].split(os.pathsep) if d]
    for pos in (_REPO.parent / "gunstore-pos", _REPO.parent / "opengunstore"):
        if (pos / "apps").is_dir():
            return sorted(pos.glob("apps/*/connector_skills"))
    return []


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between the opening and closing `---` of a SKILL.md: kept
    to plain one-line scalars, so every host's YAML parse matches this one."""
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


SKILLS = {p.parent.name: p.read_text(encoding="utf-8")
          for d in _skill_dirs() for p in sorted(d.glob("*/SKILL.md"))}
# Backticked words in a skill that are neither a tool nor a tool's parameter: values
# and fields of what the tools return.
NOT_ARGUMENTS = {"ad.records", "next_step", "state", "completed", "repaired_from_ledger",
                 "fb_unreachable", "expected", "first_count", "needs_reason", "deal_owner",
                 # keys inside the receive_goods payload and trade_in_intake's firearm
                 "acquisition_source", "seller_payment_method", "seller_payment_reference",
                 "no_serial_qty", "no_serial", "no_serial_confirmed", "confirmed_serials"}
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def _full_surface():
    """name -> parameter names, for every tool the full connector registers by default."""
    with _env({**HTTP_ENV, "GUNSTORE_MCP_MODE": "full"}), \
            patch("gunstore_mcp.tools.curated._load_env", lambda: None), \
            patch("gunstore_mcp.tools.distributor._load_env", lambda: None):
        mcp = server.build()
    tools = asyncio.run(mcp.list_tools())
    return mcp, {t.name: _words(t.input_schema) for t in tools}


def _words(schema) -> set[str]:
    """A tool's parameter names and the string values its parameters accept."""
    out = set()
    if isinstance(schema, dict):
        out |= set(schema.get("properties") or {})
        out |= {v for v in schema.get("enum") or () if isinstance(v, str)}
        for v in schema.values():
            out |= _words(v)
    elif isinstance(schema, list):
        for v in schema:
            out |= _words(v)
    return out


@unittest.skipUnless(SKILLS or os.environ.get("CI"), "no POS checkout to read skills from")
class Content(_Fresh, unittest.TestCase):
    def test_there_are_skills(self):
        self.assertGreaterEqual(len(SKILLS), 4, f"no skills found in {_skill_dirs()}")

    def test_frontmatter_is_plain_yaml_a_host_parses_the_same_way(self):
        for name, text in SKILLS.items():
            with self.subTest(name):
                fm = frontmatter(text)
                self.assertEqual(set(fm), {"name", "description"})
                self.assertEqual(fm["name"], name)
                self.assertRegex(name, _NAME)
                self.assertLessEqual(len(name), 64)
                d = fm["description"]
                self.assertLessEqual(len(d), 1024)
                # A plain YAML scalar: no ": " or " #" inside, no leading indicator.
                self.assertNotIn(": ", d)
                self.assertNotIn(" #", d)
                self.assertNotRegex(d[0], r"[-?:,\[\]{}#&*!|>'\"%@`]")

    def test_every_tool_and_argument_named_exists_on_the_full_connector(self):
        """A renamed tool or argument fails here, not in front of a customer."""
        _, surface = _full_surface()
        arguments = set().union(*surface.values())
        for name, text in SKILLS.items():
            for word in re.findall(r"`([a-z][a-z0-9_.]*)(?:\(|`)", text):
                if "_" not in word and "." not in word:
                    continue
                with self.subTest(skill=name, word=word):
                    self.assertTrue(word in surface or word in arguments or word in NOT_ARGUMENTS,
                                    f"{name} names `{word}`, which is no tool or argument")

    def test_arguments_in_a_call_belong_to_that_tool(self):
        """`tool(arg, other=value)` in a skill: every argument name is one of that tool's."""
        _, surface = _full_surface()
        for name, text in SKILLS.items():
            for tool, inner in re.findall(r"`([a-z][a-z0-9_]*)\(([^`]*)\)`", text):
                inner = re.sub(r"\[[^\]]*\]|\{[^}]*\}", "", inner)  # values, not names
                for part in inner.split(","):
                    arg = part.split("=")[0].strip()
                    if not arg or arg == "...":
                        continue
                    with self.subTest(skill=name, call=f"{tool}({arg})"):
                        self.assertIn(tool, surface)
                        self.assertIn(arg, surface[tool])


class _FakePOS:
    """ffl_core.api.connector_skills, in memory: one skill of two files."""
    FILES = {"skill://ffl_core/demo/SKILL.md": "---\nname: demo\ndescription: Demo\n---\nBody\n",
             "skill://ffl_core/demo/ref/notes.md": "Notes\n"}

    def __init__(self):
        self.calls = []

    def entry(self):
        return {"uri": "skill://ffl_core/demo/SKILL.md",
                "frontmatter": {"name": "demo", "description": "Demo"},
                "resources": [{"uri": u, "size": len(t.encode()),
                               "digest": "sha256:" + hashlib.sha256(t.encode()).hexdigest()}
                              for u, t in sorted(self.FILES.items())]}

    def get_method(self, method, params=None):
        self.calls.append((method, params))
        name = method.removeprefix("ffl_core.api.connector_skills.")
        cache = {"ttlMs": 300000, "cacheScope": "private"}
        if name == "list_skills":
            return {"skills": [self.entry()], **cache}
        uri = params["uri"]
        if name == "get_skill" and uri == self.entry()["uri"]:
            return {"skill": self.entry(), **cache}
        if name == "read_skill_file" and uri in self.FILES:
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": self.FILES[uri]}]}
        if name == "read_skill_file" and uri.endswith(".bin"):
            return {"contents": [{"uri": uri, "blob": base64.b64encode(b"\x00\xff").decode()}]}
        raise FrappeAPIError(404, "DoesNotExistError", ["Unknown skill resource"])


class Wire(_Fresh, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.pos = _FakePOS()
        p = patch("gunstore_mcp.skills.get_client", return_value=self.pos)
        p.start()
        self.addCleanup(p.stop)

    def test_only_the_full_connector_offers_skills(self):
        mcp, _ = _full_surface()
        self.assertIn(skills.IDENTIFIER, mcp._lowlevel_server.extensions)
        templates = asyncio.run(mcp.list_resource_templates())
        self.assertIn(skills.TEMPLATE, {t.uri_template for t in templates})
        with _env({**HTTP_ENV, "GUNSTORE_MCP_MODE": "cpa"}):
            cpa = server.build()
        self.assertNotIn(skills.IDENTIFIER, cpa._lowlevel_server.extensions)
        self.assertEqual(asyncio.run(cpa.list_resource_templates()), [])

    def _server(self):
        srv = server.GunstoreMCP("t", extensions=[skills.SkillsExtension()])
        skills.register(srv)
        return srv

    def test_list_get_and_read_agree_byte_for_byte(self):
        ext = skills.SkillsExtension()
        listed = asyncio.run(ext._list(None, None))
        self.assertEqual(listed["skills"], [self.pos.entry()])
        self.assertEqual(self.pos.calls[-1],
                         ("ffl_core.api.connector_skills.list_skills", {"cursor": None}))

        async def read_all():
            async with Client(self._server(), mode="2026-07-28") as c:
                out = {}
                for f in listed["skills"][0]["resources"]:
                    res = await c.read_resource(f["uri"])
                    out[f["uri"]] = (res.contents[0].text.encode(), f)
                return out

        files = asyncio.run(read_all())
        self.assertEqual(set(files), set(_FakePOS.FILES))
        for uri, (data, f) in files.items():
            with self.subTest(uri):
                self.assertEqual(len(data), f["size"])
                self.assertEqual("sha256:" + hashlib.sha256(data).hexdigest(), f["digest"])

    def test_a_binary_file_comes_back_as_bytes(self):
        self.assertEqual(skills.read_file("ffl_core", "demo/x.bin"), b"\x00\xff")

    def test_get_answers_a_served_skill_and_refuses_another(self):
        ext = skills.SkillsExtension()
        uri = self.pos.entry()["uri"]
        got = asyncio.run(ext._get(None, skills.GetSkillParams(uri=uri)))
        self.assertEqual(got["skill"]["uri"], uri)
        with self.assertRaises(Exception) as e:
            asyncio.run(ext._get(None, skills.GetSkillParams(uri="skill://ffl_core/nope/SKILL.md")))
        self.assertEqual(e.exception.error.code, -32602)

    def test_reading_an_unknown_file_is_invalid_params(self):
        with self.assertRaises(MCPError) as e:
            asyncio.run(self._server().read_resource("skill://ffl_core/nope/SKILL.md"))
        self.assertEqual(e.exception.error.code, -32602)


if __name__ == "__main__":
    unittest.main()
