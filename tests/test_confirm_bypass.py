"""No path through the generic tools submits or cancels a document without the user's yes."""
import unittest
from unittest.mock import MagicMock, patch

from gunstore_mcp import frappe_client
from gunstore_mcp.safety import WriteRefused
from gunstore_mcp.tools import generic

MAPPER = "frappe.model.mapper.make_mapped_doc"


class FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        return lambda fn: self.tools.setdefault(fn.__name__, fn)


class Bypass(unittest.TestCase):
    def setUp(self):
        mcp = FakeMCP()
        generic.register(mcp)
        self.run_method = mcp.tools["frappe_run_method"]
        self.client = MagicMock()
        for p in (patch.object(generic, "get_client", return_value=self.client),
                  patch.object(generic, "_method_verb", lambda client, method: "POST")):
            p.start()
            self.addCleanup(p.stop)

    def refused(self, method, kwargs=None, confirm=True):
        with self.subTest(method=method, kwargs=kwargs):
            with self.assertRaises(WriteRefused) as e:
                self.run_method(method, kwargs, confirm=confirm)
            self.assertEqual(self.client.mock_calls, [])
            return str(e.exception)

    def test_savedocs_is_refused_under_any_module_even_with_confirm(self):
        for method in ("frappe.desk.form.save.savedocs", "some.module.savedocs",
                       "frappe.desk.doctype.system_console.system_console.execute_code",
                       "frappe.email.inbox.set_value"):
            self.refused(method, {"doc": "{}", "action": "Submit"})

    def test_a_document_method_cannot_submit_or_cancel(self):
        for alias in ("run_doc_method", "runserverobj", "frappe.handler.run_doc_method"):
            for inner in ("submit", "cancel", "discard", "Submit "):
                self.refused(alias, {"method": inner, "dt": "Sales Invoice", "dn": "X"})

    def test_state_changes_need_confirm(self):
        for method in ("frappe.desk.form.save.discard", "frappe.model.workflow.apply_workflow",
                       "frappe.workflow.doctype.workflow_action.workflow_action.apply_workflow",
                       "run_doc_method"):
            self.assertIn("confirm=true", self.refused(method, {"method": "fetch"}, confirm=False))
        self.run_method("frappe.model.workflow.apply_workflow", {"action": "Approve"}, confirm=True)
        self.client.call_method.assert_called_once()

    def test_a_method_run_through_another_is_checked_too(self):
        dispose = "ffl_core.api.manual_order.dispose_order"
        self.assertIn(dispose, self.refused(MAPPER, {"method": dispose, "source_name": "X"}, confirm=False))
        self.refused(MAPPER, {"method": "frappe.desk.form.save.savedocs", "source_name": "X"})
        self.refused(MAPPER, {"method": "frappe.client.submit", "source_name": "X"})
        self.run_method(MAPPER, {
            "method": "erpnext.selling.doctype.quotation.quotation.make_sales_order", "source_name": "X"})
        self.client.call_method.assert_called_once()

    def test_a_method_name_cannot_carry_a_url(self):
        for method in ("../resource/ToDo", "../v2/document/X/N/method/submit", "a.b?x=1", "a.b#x",
                       "frappe.desk.form.save.savedoc%73", "a.b/", " a.b", "a.b\n", ""):
            self.refused(method)

    def test_the_client_refuses_it_for_every_tool(self):
        client = frappe_client.FrappeClient.__new__(frappe_client.FrappeClient)
        client.mode, client._request = "full", MagicMock()
        for call in (client.call_method, client.get_method):
            with self.assertRaises(ValueError):
                call("../resource/ToDo")
        client._request.assert_not_called()
        client.create_document("../method/frappe.desk.form.save.savedocs", {})
        self.assertEqual(client._request.call_args.args[1],
                         "/api/resource/..%2Fmethod%2Ffrappe.desk.form.save.savedocs")


if __name__ == "__main__":
    unittest.main()
