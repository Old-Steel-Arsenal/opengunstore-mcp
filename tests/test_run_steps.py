"""run_steps against a stub POS over real HTTP: one form for the whole list, nothing
written before the yes, in order, stopping at the first failure."""
import asyncio
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import unquote

from mcp import Client
from mcp.types import ElicitResult

from gunstore_mcp import audit, config, frappe_client, server, steps
from gunstore_mcp.modes import listing

MOVE = "ffl_integrations.fastbound.importer.reassign_serial_to_item"


class StubPOS(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        doctype, name = unquote(self.path.split("?")[0]).split("/")[-2:]
        doc = self.server.docs.get((doctype, name))
        self._reply(200, {"data": doc}) if doc else self._reply(404, {"exc_type": "DoesNotExistError"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
        path = unquote(self.path)
        if path.endswith("action_catalog.list_actions"):  # a read: which verb a method takes
            return self._reply(404, {"exc_type": "DoesNotExistError"})
        self.server.writes.append((path, body))
        if any(bad in json.dumps(body) for bad in self.server.fail_on):
            return self._reply(417, {"exception": "refused by the POS"})
        if path.startswith("/api/resource/"):
            doctype = path.rsplit("/", 1)[-1]
            doc = {**body, "doctype": doctype, "name": f"NEW-{len(self.server.docs)}", "docstatus": 0}
            self.server.docs[(doctype, doc["name"])] = doc
            return self._reply(200, {"data": doc})
        if path.endswith("frappe.client.submit"):
            return self._reply(200, {"message": {**body["doc"], "docstatus": 1}})
        ok = not any(bad in json.dumps(body) for bad in self.server.answers_not_ok)
        self._reply(200, {"message": {"ok": ok}})


class Base(unittest.TestCase):
    def setUp(self):
        self.pos = ThreadingHTTPServer(("127.0.0.1", 0), StubPOS)
        self.pos.docs, self.pos.writes, self.pos.fail_on = {}, [], []
        self.pos.answers_not_ok = []
        threading.Thread(target=self.pos.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.pos.server_close)
        self.addCleanup(self.pos.shutdown)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GUNSTORE_MCP_", "FRAPPE_"))}
        env.update(FRAPPE_BASE_URL=f"http://127.0.0.1:{self.pos.server_port}",
                   FRAPPE_API_KEY="k", FRAPPE_API_SECRET="s")
        for p in (patch.dict(os.environ, env, clear=True), patch.object(config, "_config", None),
                  patch.object(config, "_load_env", lambda: None),
                  patch.object(frappe_client, "_client", None)):
            p.start()
            self.addCleanup(p.stop)
        self.srv = server.build()
        self.asked = []

    def call(self, tool, args, action="accept", form=True):
        async def answer(context, params):
            self.asked.append(params.message)
            self.writes_when_asked = len(self.pos.writes)
            return ElicitResult(action=action, content={} if action == "accept" else None)

        async def run():
            async with Client(self.srv, mode="2026-07-28",
                              elicitation_callback=answer if form else None) as c:
                return await c.call_tool(tool, args)

        res = asyncio.run(run())
        return res.is_error, res.content[0].text


class RunSteps(Base):
    def moves(self, *serials):
        return {"steps": [{"tool": "frappe_run_method", "arguments": {
            "method": MOVE, "kwargs": {"serial": s, "target_item": "MODEL-2"}}} for s in serials]}

    def serials(self):
        return [b["serial"] for _, b in self.pos.writes]

    def test_fifteen_guns_are_one_form_that_names_each(self):
        guns = [f"B{n}" for n in range(15)]
        err, text = self.call("run_steps", self.moves(*guns))
        self.assertFalse(err, text)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.writes_when_asked, 0)
        for g in guns:
            self.assertIn(f"serial: {g}, target_item: MODEL-2", self.asked[0])
        self.assertEqual(self.serials(), guns)

    def test_decline_writes_nothing(self):
        err, text = self.call("run_steps", self.moves("B1", "B2"), action="decline")
        self.assertTrue(err)
        self.assertIn("did not confirm", text)
        self.assertEqual(self.pos.writes, [])

    def test_stops_at_the_first_failure_and_says_where(self):
        self.pos.fail_on = ["B2"]
        err, text = self.call("run_steps", self.moves("B1", "B2", "B3"))
        self.assertTrue(err)
        self.assertIn("Stopped at step 2", text)
        self.assertIn("Done, do not repeat: 1 ", text)
        self.assertIn("Not started after it: 3", text)
        self.assertEqual(self.serials(), ["B1", "B2"])

    def test_an_answer_that_says_not_ok_stops_the_list_too(self):
        self.pos.answers_not_ok = ["B1"]
        err, text = self.call("run_steps", self.moves("B1", "B2"))
        self.assertTrue(err)
        self.assertIn("Stopped at step 1", text)
        self.assertEqual(self.serials(), ["B1"])

    def test_a_draft_is_created_and_submitted_with_the_amounts_on_the_form(self):
        self.pos.docs[("Sales Invoice", "SI-1")] = {
            "doctype": "Sales Invoice", "name": "SI-1", "customer": "Pat", "grand_total": 135.28,
            "items": [{"item_code": "AMMO", "qty": 1, "rate": 124.97}]}
        err, text = self.call("run_steps", {"steps": [
            {"tool": "frappe_submit_document", "arguments": {"doctype": "Sales Invoice", "name": "SI-1"}},
            {"tool": "frappe_create_document", "arguments": {"doctype": "Journal Entry", "values": {
                "accounts": [{"account": "Debtors", "debit_in_account_currency": 135.28}]}}},
            {"tool": "frappe_submit_document", "arguments": {
                "doctype": "Journal Entry", "name": "{{2.name}}"}}]})
        self.assertFalse(err, text)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("customer: Pat, grand_total: 135.28, items: [1 x AMMO, rate: 124.97]", self.asked[0])
        self.assertIn("account: Debtors, debit_in_account_currency: 135.28", self.asked[0])
        self.assertIn("submit Journal Entry <name from step 2>", self.asked[0])
        submitted = [b["doc"]["name"] for p, b in self.pos.writes if p.endswith("client.submit")]
        self.assertEqual(submitted, ["SI-1", "NEW-1"])

    def form(self, *steps_):
        """The form a list shows (declined)."""
        err, text = self.call("run_steps", {"steps": [
            {"tool": t, "arguments": a} for t, a in steps_]}, action="decline")
        self.assertTrue(self.asked, text)
        return self.asked.pop()

    def test_the_form_shows_the_record_behind_a_payment_or_a_disposition(self):
        self.pos.docs[("Sales Invoice", "SI-50")] = {
            "customer": "Pat", "outstanding_amount": 50, "ffl_destination_ffl": "FFL-9",
            "items": [{"item_code": "GUN", "qty": 1, "serial_no": "SN7"}]}
        form = self.form(("record_payment", {"sales_invoice": "SI-50", "mode_of_payment": "Zelle",
                                             "transaction_number": "SI-50"}),
                         ("dispose_order", {"sales_invoice": "SI-50"}))
        self.assertIn("amount: all that is outstanding", form)
        self.assertIn("outstanding_amount: 50", form)
        self.assertIn("transaction_number: SI-50", form)
        self.assertRegex(form, r"2\. dispose_order SI-50 .*FFL-9.*1 x GUN, serial_no: SN7")

    def test_the_form_shows_the_gun_of_a_bound_book_draft(self):
        self.pos.docs[("FFL Disposition", "D-1")] = {
            "item": "GUN", "serial": "SN7", "destination_ffl": "FFL-9"}
        form = self.form(("frappe_submit_document", {"doctype": "FFL Disposition", "name": "D-1"}))
        self.assertIn("serial: SN7, destination_ffl: FFL-9", form)

    def test_the_form_leaves_nothing_the_caller_sends_out(self):
        rows = [{"item_code": "GUN", "qty": 1, "rate": 0, "serials": [f"SN{n}"],
                 "zero_cost_confirmed": 1} for n in range(40)]
        form = self.form(
            ("receive_goods", {"payload": {"items": rows}}),
            ("frappe_update_document", {"doctype": "Customer", "name": "Pat", "values": {
                "territory": "", "date_of_birth": "1909-01-01", "api_key": "hush"}}))
        self.assertIn("serials: SN39, zero_cost_confirmed: 1", form)
        self.assertIn("territory: (empty), date_of_birth: 1909-01-01, api_key: (credential, not sent)", form)
        self.assertNotIn("hush", form)

    def test_a_list_too_long_to_read_is_refused(self):
        err, text = self.call("run_steps", {"steps": [{"tool": "receive_goods", "arguments": {
            "payload": {"note": "x" * steps.TEXT_MAX}}}]})
        self.assertTrue(err)
        self.assertIn("too long", text)
        self.assertEqual(self.asked, [])

    def test_a_draft_an_earlier_step_changes_is_not_shown_with_its_old_amounts(self):
        self.pos.docs[("Sales Invoice", "SI-1")] = {"customer": "Pat", "grand_total": 100}
        form = self.form(
            ("frappe_update_document", {"doctype": "Sales Invoice", "name": "SI-1", "values": {"rate": 900}}),
            ("frappe_submit_document", {"doctype": "Sales Invoice", "name": "SI-1"}),
            ("record_payment", {"sales_invoice": "SI-1", "mode_of_payment": "Cash"}))
        self.assertIn("2. submit Sales Invoice SI-1 (before step 1 changes it: customer: Pat", form)
        self.assertIn("before step 2 changes it", form)

    def test_web_and_gunbroker_dispositions_show_the_assigned_guns(self):
        order = {"customer_name": "Pat", "serials": [{"item_code": "GUN", "confirmed_serial": "SN7"}]}
        self.pos.docs[("Woo Online Order", "W-1")] = self.pos.docs[("GunBroker Order", "G-1")] = order
        form = self.form(("dispose_web_order", {"woo_online_order": "W-1"}),
                         ("gb_dispose_order", {"gunbroker_order": "G-1"}))
        self.assertEqual(form.count("confirmed_serial: SN7"), 2)

    def test_a_zero_price_and_the_direction_of_a_payment_are_shown(self):
        self.pos.docs[("Purchase Receipt", "PR-1")] = {
            "grand_total": 0, "items": [{"item_code": "GUN", "qty": 1, "rate": 0}]}
        self.pos.docs[("Payment Entry", "PE-1")] = {"payment_type": "Pay", "party": "Pat", "paid_amount": 5}
        form = self.form(
            ("frappe_submit_document", {"doctype": "Purchase Receipt", "name": "PR-1"}),
            ("frappe_submit_document", {"doctype": "Payment Entry", "name": "PE-1"}))
        self.assertIn("grand_total: 0, items: [1 x GUN, rate: 0]", form)
        self.assertIn("payment_type: Pay", form)

    def test_a_4473_override_is_not_part_of_a_list(self):
        self.pos.docs[("FFL Disposition", "D-1")] = {"serial": "SN7", "manual_override": 1}
        for tool, args in (("frappe_submit_document", {"doctype": "FFL Disposition", "name": "D-1"}),
                           ("frappe_create_document", {"doctype": "FFL Disposition",
                                                       "values": {"manual_override": 1}})):
            err, text = self.call("run_steps", {"steps": [{"tool": tool, "arguments": args}]})
            self.assertIn("4473 override is confirmed on its own", text)
        self.assertEqual((self.asked, self.pos.writes), ([], []))

    def test_a_submit_the_pos_only_queued_stops_the_list(self):
        self.pos.docs[("Stock Reconciliation", "SR-1")] = {"doctype": "Stock Reconciliation", "name": "SR-1"}
        with patch.object(frappe_client.FrappeClient, "submit_document",
                          lambda self, d, n: {"doctype": d, "name": n, "docstatus": 0}):
            err, text = self.call("run_steps", {"steps": [
                {"tool": "frappe_submit_document", "arguments": {
                    "doctype": "Stock Reconciliation", "name": "SR-1"}}, *self.moves("B1")["steps"]]})
        self.assertIn("still a draft", text)
        self.assertEqual(self.pos.writes, [])

    def test_the_audit_error_does_not_hold_the_list(self):
        errors = []
        def ask():
            raise audit.ConfirmationNeeded("2 step(s):\n1. submit X (customer: Pat)")
        with patch.object(audit, "start", lambda *a: "L"), patch.object(
                audit, "finish", lambda *a, error=None: errors.append(error)):
            with self.assertRaises(audit.ConfirmationNeeded):
                audit.audited(ask, "run_steps", "full", (), {})
        self.assertEqual(errors, ["ConfirmationNeeded: 2 step(s):"])

    def test_a_stripped_field_does_not_lose_the_new_name(self):
        err, text = self.call("run_steps", {"steps": [
            {"tool": "frappe_create_document", "arguments": {"doctype": "Note", "values": {
                "title": "t", "api_key": "hush", "error": "old"}}},
            {"tool": "frappe_submit_document", "arguments": {"doctype": "Note", "name": "{{1.name}}"}}]})
        self.assertFalse(err, text)

    def test_docstatus_cannot_submit_or_cancel_through_create_or_update(self):
        for tool, args in (("frappe_create_document", {"doctype": "X", "values": {"docstatus": 1}}),
                           ("frappe_update_document", {"doctype": "X", "name": "N", "values": {"docstatus": 2}}),
                           ("frappe_update_document", {"doctype": "X", "name": "N",
                                                       "values": {"data": {"docstatus": 2}}})):
            for call in ((tool, args), ("run_steps", {"steps": [{"tool": tool, "arguments": args}]})):
                err, text = self.call(*call)
                self.assertTrue(err)
                self.assertIn("cannot be", text)
        self.assertEqual((self.asked, self.pos.writes), ([], []))

    def test_a_draft_changed_after_the_question_is_asked_about_again(self):
        doc = {"doctype": "Sales Invoice", "name": "SI-1", "customer": "Pat", "grand_total": 10}
        self.pos.docs[("Sales Invoice", "SI-1")] = doc

        async def answer(context, params):
            self.asked.append(params.message)
            doc["grand_total"] = 999
            return ElicitResult(action="accept", content={})

        async def run():
            async with Client(self.srv, mode="2026-07-28", elicitation_callback=answer) as c:
                return await c.call_tool("run_steps", {"steps": [{
                    "tool": "frappe_submit_document",
                    "arguments": {"doctype": "Sales Invoice", "name": "SI-1"}}]})

        asyncio.run(run())
        self.assertEqual(len(self.asked), 2)
        self.assertIn("999", self.asked[1])

    def test_what_is_confirmed_on_its_own_cannot_be_in_a_list(self):
        for step in ({"tool": "refund_card_charge", "arguments": {"terminal_payment": "T", "reason": "r"}},
                     {"tool": "charge_saved_card", "arguments": {}},
                     {"tool": "frappe_delete_document", "arguments": {"doctype": "Item", "name": "X"}},
                     {"tool": "frappe_cancel_document", "arguments": {"doctype": "Item", "name": "X"}},
                     {"tool": "manager_override_4473", "arguments": {}},
                     {"tool": "correct_firearm", "arguments": {}},
                     {"tool": "manage_extension", "arguments": {}},
                     {"tool": "marketing_campaign", "arguments": {}},
                     {"tool": "run_steps", "arguments": {"steps": []}},
                     {"tool": "frappe_run_method", "arguments": {
                         "method": "ffl_integrations.payments.api.refund_pos_invoice"}},
                     # without items this stages the invoice, a write with no confirmation
                     {"tool": "distributor_receive", "arguments": {"invoice_name": "INV"}}):
            with self.subTest(step=step):
                err, text = self.call("run_steps", {"steps": [
                    *self.moves("B1")["steps"], step]})
                self.assertTrue(err)
                self.assertIn("Nothing was done. Step 2", text)
        self.assertEqual((self.asked, self.pos.writes), ([], []))

    def test_bad_references_and_shapes_are_refused_before_anything_runs(self):
        submit = {"tool": "frappe_submit_document", "arguments": {"doctype": "X", "name": "{{1.name}}"}}
        for ref in ("{{1}}", "{{step1.name}}", "{{1.items.0.name}}", "{{ 1.name"):
            step = {"tool": "frappe_submit_document", "arguments": {"doctype": "X", "name": ref}}
            err, text = self.call("run_steps", {"steps": [*self.moves("B1")["steps"], step]})
            self.assertIn("is written {{1.name}}", text)
        for bad in ([], self.moves(*"x" * 31)["steps"], [submit], [{"tool": "receive_goods", "args": {}}]):
            self.assertTrue(self.call("run_steps", {"steps": bad})[0])
        self.assertEqual((self.asked, self.pos.writes), ([], []))

    def test_a_client_without_forms_gets_the_list_and_needs_confirm_true(self):
        err, text = self.call("run_steps", self.moves("B1"), form=False)
        self.assertTrue(err)
        self.assertIn("serial: B1", text)
        self.assertEqual(self.pos.writes, [])
        self.assertFalse(self.call("run_steps", {**self.moves("B1"), "confirm": True}, form=False)[0])
        self.assertEqual(self.serials(), ["B1"])

    def test_no_step_starts_after_the_time_budget(self):
        with patch.object(steps, "TIME_BUDGET", -1):
            err, text = self.call("run_steps", self.moves("B1", "B2"))
        self.assertTrue(err)
        self.assertIn("not started", text)
        self.assertEqual(self.serials(), ["B1"])

    def test_each_step_leaves_its_own_audit_row(self):
        rows = []
        with patch.object(steps, "AUDIT_SURFACE", "full"), \
                patch.object(audit, "start", lambda tool, surface, args: rows.append((tool, args)) or "L"), \
                patch.object(audit, "finish", lambda *a, **k: None):
            self.assertFalse(self.call("run_steps", self.moves("B1", "B2"))[0])
        self.assertEqual([a["kwargs"]["serial"] for _, a in rows], ["B1", "B2"])

    def test_every_listable_tool_exists_and_stops_before_writing(self):
        samples = {
            "frappe_create_document": {"doctype": "ToDo", "values": {"a": 1}},
            "frappe_update_document": {"doctype": "ToDo", "name": "T", "values": {"a": 1}},
            "frappe_submit_document": {"doctype": "ToDo", "name": "T"},
            "frappe_run_method": {"method": MOVE},
            "record_payment": {"sales_invoice": "S", "mode_of_payment": "Cash"},
            "gb_record_payment": {"gunbroker_order": "G", "mode_of_payment": "GunBroker Check",
                                  "amount": 5, "reference_no": "9"},
            "receive_goods": {"payload": {"items": []}},
            "distributor_receive": {"do_name": "D", "items": [{"line_name": "L", "qty": 1}]},
            "dispose_order": {"sales_invoice": "S"}, "dispose_web_order": {"woo_online_order": "W"},
            "gb_dispose_order": {"gunbroker_order": "G"},
            "woo_push_item": {"item_code": "I"}, "woo_delist_item": {"item_code": "I"},
            "woo_push_serial": {"serial_no": "S"}, "woo_delist_serial": {"serial_no": "S"},
        }
        self.assertEqual(set(samples), steps.LISTABLE)
        for tool, args in samples.items():
            with self.subTest(tool=tool):
                self.assertTrue(steps._checked(tool, args))
        self.assertEqual(self.pos.writes, [])

    def test_the_client_refuses_every_write_while_listing(self):
        token = listing.set(True)
        try:
            with self.assertRaisesRegex(RuntimeError, "before the user confirmed"):
                frappe_client.get_client().call_method("x.y")
        finally:
            listing.reset(token)
        self.assertEqual(self.pos.writes, [])


class NoConfirmation(Base):
    """The low-risk writes run without a form; an old confirm argument does no harm."""

    def test_they_run_without_asking(self):
        for tool, args in (("atf_verify_ffl", {"ffl_number": "1"}),
                           ("verify_supplier_ffl", {"supplier_name": "S"}),
                           ("verify_customer_ffl", {"customer_name": "C"}),
                           ("crm_note_task", {"what": "note", "kind": "deal", "name": "D", "title": "T"}),
                           ("inventory_count_scan", {"count": "C", "code": "1"}),
                           ("storage_scan_move", {"to_location": "A", "code": "1", "confirm": True})):
            with self.subTest(tool=tool):
                before = len(self.pos.writes)
                err, text = self.call(tool, args)
                self.assertFalse(err, text)
                self.assertEqual(len(self.pos.writes), before + 1)
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
