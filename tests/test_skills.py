"""The workflow skills this server serves (Skills over MCP, gunstore_mcp/skills.py)."""
import asyncio
import hashlib
import re
import unittest
from unittest.mock import patch

from mcp import Client

from gunstore_mcp import server, skills
from tests.test_remote import HTTP_ENV, _env, _Fresh

SKILLS = skills.load()
# Backticked words in a skill that are neither a tool nor a tool's parameter: values
# and fields of what the tools return.
NOT_ARGUMENTS = {"ad.records", "next_step", "state", "completed", "repaired_from_ledger",
                 "fb_unreachable", "expected", "first_count", "needs_reason", "deal_owner",
                 # keys inside receive_goods' payload
                 "acquisition_source", "seller_payment_method", "seller_payment_reference"}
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


class Content(_Fresh, unittest.TestCase):
    def test_there_are_skills(self):
        self.assertGreaterEqual(len(SKILLS), 4)

    def test_frontmatter_is_plain_yaml_a_host_parses_the_same_way(self):
        for s in SKILLS:
            with self.subTest(s.name):
                self.assertEqual(set(s.frontmatter), {"name", "description"})
                self.assertRegex(s.name, _NAME)
                self.assertLessEqual(len(s.name), 64)
                d = s.frontmatter["description"]
                self.assertLessEqual(len(d), 1024)
                # A plain YAML scalar: no ": " or " #" inside, no leading indicator.
                self.assertNotIn(": ", d)
                self.assertNotIn(" #", d)
                self.assertNotRegex(d[0], r"[-?:,\[\]{}#&*!|>'\"%@`]")

    def test_every_tool_and_argument_named_exists_on_the_full_connector(self):
        """A renamed tool or argument fails here, not in front of a customer."""
        _, surface = _full_surface()
        arguments = set().union(*surface.values())
        for s in SKILLS:
            text = s.files[s.uri].decode()
            for word in re.findall(r"`([a-z][a-z0-9_.]*)(?:\(|`)", text):
                if "_" not in word and "." not in word:
                    continue
                with self.subTest(skill=s.name, word=word):
                    self.assertTrue(word in surface or word in arguments or word in NOT_ARGUMENTS,
                                    f"{s.name} names `{word}`, which is no tool or argument")

    def test_arguments_in_a_call_belong_to_that_tool(self):
        """`tool(arg, other=value)` in a skill: every argument name is one of that tool's."""
        _, surface = _full_surface()
        for s in SKILLS:
            text = s.files[s.uri].decode()
            for tool, inner in re.findall(r"`([a-z][a-z0-9_]*)\(([^`]*)\)`", text):
                inner = re.sub(r"\[[^\]]*\]|\{[^}]*\}", "", inner)  # values, not names
                for part in inner.split(","):
                    name = part.split("=")[0].strip()
                    if not name or name == "...":
                        continue
                    with self.subTest(skill=s.name, call=f"{tool}({name})"):
                        self.assertIn(tool, surface)
                        self.assertIn(name, surface[tool])

    def test_store_names_stay_out(self):
        for s in SKILLS:
            for data in s.files.values():
                text = data.decode().lower()
                for store in ("old steel", "oldsteel", "caligunsandammo", "allalpha", "all alpha"):
                    self.assertNotIn(store, text, s.name)


class Wire(_Fresh, unittest.TestCase):
    def test_only_the_full_connector_offers_skills(self):
        mcp, _ = _full_surface()
        self.assertIn(skills.IDENTIFIER, mcp._lowlevel_server.extensions)
        with _env({**HTTP_ENV, "GUNSTORE_MCP_MODE": "cpa"}):
            cpa = server.build()
        self.assertNotIn(skills.IDENTIFIER, cpa._lowlevel_server.extensions)

    def test_list_get_and_read_agree_byte_for_byte(self):
        ext = skills.SkillsExtension()
        srv = server.GunstoreMCP("t", extensions=[ext])
        listed = asyncio.run(ext._list(None, None))
        self.assertEqual((listed["resultType"], listed["cacheScope"]), ("complete", "public"))
        self.assertEqual({e["uri"] for e in listed["skills"]}, {s.uri for s in SKILLS})

        async def read_all():
            async with Client(srv, mode="2026-07-28") as c:
                out = {}
                for entry in listed["skills"]:
                    for f in entry["resources"]:
                        res = await c.read_resource(f["uri"])
                        out[f["uri"]] = (res.contents[0].text.encode(), f)
                return out

        files = asyncio.run(read_all())
        for uri, (data, f) in files.items():
            with self.subTest(uri):
                self.assertEqual(len(data), f["size"])
                self.assertEqual("sha256:" + hashlib.sha256(data).hexdigest(), f["digest"])

    def test_get_answers_a_served_skill_and_refuses_another(self):
        ext = skills.SkillsExtension()
        uri = SKILLS[0].uri
        got = asyncio.run(ext._get(None, skills.GetSkillParams(uri=uri)))
        self.assertEqual(got["skill"]["uri"], uri)
        with self.assertRaises(Exception) as e:
            asyncio.run(ext._get(None, skills.GetSkillParams(uri="skill://nope/SKILL.md")))
        self.assertEqual(e.exception.error.code, -32602)


if __name__ == "__main__":
    unittest.main()
