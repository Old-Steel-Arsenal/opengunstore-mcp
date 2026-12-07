"""tools/list carries each tool's first docstring paragraph; tool_help returns the rest
(gunstore_mcp/summaries.py)."""
from __future__ import annotations

import asyncio
import unittest

from gunstore_mcp import server, summaries


def _tools(mode: str) -> dict:
    mcp = server.MCPServer("t")
    server.register_tools(mcp, mode=mode)
    return {t.name: t for t in asyncio.run(mcp.list_tools())}


class Summaries(unittest.TestCase):
    def test_every_summary_fits(self):
        """A first paragraph over the limit: split the docstring after the sentence that
        says what the tool does and when to use it; details go in later paragraphs."""
        cap = summaries.SUMMARY_MAX + len(summaries.MORE_MARK)
        long = {n: len(t.description) for n, t in _tools("full").items() if len(t.description) > cap}
        self.assertEqual(long, {}, f"first docstring paragraph over {summaries.SUMMARY_MAX} chars")

    def test_the_list_carries_the_summary_and_tool_help_the_rest(self):
        tools = _tools("full")
        desc = tools["create_order"].description
        self.assertTrue(desc.endswith(summaries.MORE_MARK))
        full = summaries.FULL_DOCS["create_order"]
        self.assertGreater(len(full), len(desc))
        self.assertTrue(full.startswith(desc[:80]))

    def test_a_one_paragraph_docstring_has_no_mark(self):
        self.assertEqual(summaries.split("Does one thing.\n    Still the first paragraph."),
                         ("Does one thing. Still the first paragraph.",
                          "Does one thing.\nStill the first paragraph."))

    def test_schemas_lose_the_title_keyword_not_a_property_named_title(self):
        schema = {"title": "X", "type": "object", "properties": {
            "title": {"title": "Title", "type": "string"},
            "cr_license": {"anyOf": [{"type": "object", "title": "A"}, {"type": "null"}], "title": "Cr License"}},
            "required": ["title"]}
        self.assertEqual(summaries.strip_titles(schema), {"type": "object", "properties": {
            "title": {"type": "string"},
            "cr_license": {"anyOf": [{"type": "object"}, {"type": "null"}]}},
            "required": ["title"]})

    def test_the_built_server_lists_compact_schemas_and_still_validates(self):
        mcp = server.build()
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        schema = tools["create_order"].input_schema
        self.assertNotIn("title", schema)
        self.assertEqual(schema["properties"]["title"], {"anyOf": [{"type": "string"}, {"type": "null"}],
                                                         "default": None})  # an argument named title stays
        self.assertFalse([n for n, p in schema["properties"].items() if "title" in p])
        with self.assertRaises(Exception):
            asyncio.run(mcp.call_tool("frappe_get_document", {"doctype": "Item"}))  # name missing

    def test_tool_help_answers_only_for_tools_on_this_surface(self):
        _tools("cpa")
        self.assertIn("find_item", summaries.FULL_DOCS)
        self.assertNotIn("create_order", summaries.FULL_DOCS)
        self.assertIn("tool_help", summaries.FULL_DOCS)


if __name__ == "__main__":
    unittest.main()
