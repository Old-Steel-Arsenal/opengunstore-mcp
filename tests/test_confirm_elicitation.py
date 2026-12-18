"""require_confirm asks the user through the client (MCP elicitation, 2026-07-28)
where it can, and falls back to confirm=true where it cannot."""
import asyncio
import unittest
from unittest.mock import patch

from mcp import Client
from mcp.types import ElicitResult

from gunstore_mcp import audit, safety, server


def _server(calls: list):
    srv = server.GunstoreMCP("t")

    @srv.tool()
    def write(x: str, confirm: bool = False) -> str:
        safety.require_confirm(f"write {x}", confirm)
        calls.append(x)
        return "done"

    @srv.tool()
    def two_steps(x: str, confirm: bool = False) -> str:
        safety.require_confirm(f"first {x}", confirm)
        safety.require_confirm(f"second {x}", confirm)
        calls.append(x)
        return "done"

    return srv


def _answer(action="accept", confirm=True):
    asked = []

    async def callback(context, params):
        asked.append(params.message)
        return ElicitResult(action=action, content={"confirm": confirm} if action == "accept" else None)

    return callback, asked


def _call(srv, tool, args, mode="2026-07-28", callback=None):
    async def run():
        async with Client(srv, mode=mode, elicitation_callback=callback) as c:
            return await c.call_tool(tool, args)

    res = asyncio.run(run())
    return res.is_error, res.content[0].text


class ElicitedConfirm(unittest.TestCase):
    def test_the_user_confirms_in_a_form_and_the_write_runs(self):
        calls = []
        cb, asked = _answer()
        self.assertEqual(_call(_server(calls), "write", {"x": "a"}, callback=cb), (False, "done"))
        self.assertEqual(calls, ["a"])
        self.assertEqual(len(asked), 1)
        self.assertIn("write a", asked[0])

    def test_confirm_true_does_not_skip_the_form(self):
        calls = []
        cb, asked = _answer(action="decline")
        err, text = _call(_server(calls), "write", {"x": "a", "confirm": True}, callback=cb)
        self.assertTrue(err)
        self.assertIn("did not confirm 'write a'", text)
        self.assertEqual(calls, [])
        self.assertEqual(len(asked), 1)

    def test_cancel_or_an_unticked_box_is_not_a_yes(self):
        for cb, why in ((_answer(action="cancel")[0], "closed or timed out"),
                        (_answer(confirm=False)[0], "unticked")):
            calls = []
            err, text = _call(_server(calls), "write", {"x": "a"}, callback=cb)
            self.assertTrue(err)
            self.assertIn("did not confirm", text)
            self.assertIn(why, text)
            self.assertEqual(calls, [])

    def test_submit_without_the_box_in_the_answer_is_a_yes(self):
        """Claude can leave a field out of content; the Submit itself is the yes."""
        asked = []

        async def cb(context, params):
            asked.append(params.requested_schema)
            return ElicitResult(action="accept", content={})

        calls = []
        self.assertEqual(_call(_server(calls), "write", {"x": "a"}, callback=cb), (False, "done"))
        self.assertEqual(calls, ["a"])
        self.assertNotIn("required", asked[0])
        self.assertIs(asked[0]["properties"]["confirm"]["default"], True)

    def test_each_confirmation_point_is_asked_once(self):
        calls = []
        cb, asked = _answer()
        self.assertEqual(_call(_server(calls), "two_steps", {"x": "a"}, callback=cb), (False, "done"))
        self.assertEqual(calls, ["a"])
        self.assertEqual([m.split(": ", 1)[-1] for m in asked], ["first a", "second a"])


class RemotePath(unittest.TestCase):
    def test_threaded_and_audited_tools_ask_too(self):
        """The remote surface runs each tool in a worker thread inside an audit record:
        the question still reaches the client, and the write runs once, after it."""
        calls, records = [], []
        srv = server.GunstoreMCP("t")

        def write(x: str, confirm: bool = False) -> str:
            safety.require_confirm(f"write {x}", confirm)
            calls.append(x)
            return "done"

        server.ThreadedMCP(srv).tool()(write)
        cb, asked = _answer()
        with patch.object(audit, "start", lambda tool, surface, args: records.append(("start", tool)) or "L"), \
                patch.object(audit, "finish", lambda log, tool, surface, error=None:
                             records.append(("finish", error))):
            self.assertEqual(_call(srv, "write", {"x": "a"}, callback=cb), (False, "done"))
        self.assertEqual(calls, ["a"])
        self.assertEqual(len(asked), 1)
        self.assertEqual(records, [("start", "write"), ("finish", "ConfirmationNeeded: write a"),
                                   ("start", "write"), ("finish", None)])


class SealedRoundState(unittest.TestCase):
    def _forge(self, state_for):
        """Ask once, then answer yes with a request_state of our own making."""
        calls = []
        srv = _server(calls)

        async def run():
            async with Client(srv, mode="2026-07-28", elicitation_callback=_answer()[0]) as c:
                first = await c.session.call_tool("write", {"x": "a"}, allow_input_required=True)
                self.assertNotIn("write a", first.request_state, "sealed, not readable")
                yes = {"confirm": ElicitResult(action="accept", content={"confirm": True})}
                args, state = state_for(first.request_state)
                return await c.session.call_tool("write", args, input_responses=yes,
                                                 request_state=state, allow_input_required=True)

        try:
            res = asyncio.run(run())
        except Exception as e:  # the SDK refuses the round with a protocol error
            res = e
        self.assertEqual(calls, [], f"ran on a forged confirmation: {res!r}")
        self.assertIn("Invalid or expired requestState", repr(res))

    def test_a_plain_state_is_refused(self):
        self._forge(lambda _: ({"x": "a"}, '{"tool": "write", "actions": ["write a"]}'))

    def test_a_sealed_state_does_not_carry_over_to_other_arguments(self):
        self._forge(lambda sealed: ({"x": "b"}, sealed))


class FallbackToConfirmFlag(unittest.TestCase):
    def _check(self, mode, callback):
        calls = []
        err, text = _call(_server(calls), "write", {"x": "a"}, mode=mode, callback=callback)
        self.assertTrue(err)
        self.assertIn("Re-call with confirm=true", text)
        self.assertEqual(calls, [])
        self.assertEqual(_call(_server(calls), "write", {"x": "a", "confirm": True}, mode=mode,
                               callback=callback), (False, "done"))
        self.assertEqual(calls, ["a"])

    def test_a_client_that_cannot_show_a_form(self):
        self._check("2026-07-28", None)

    def test_an_older_protocol_session(self):
        # Stateless remote sessions before 2026-07-28 have no channel to ask on.
        cb, asked = _answer()
        self._check("legacy", cb)
        self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
