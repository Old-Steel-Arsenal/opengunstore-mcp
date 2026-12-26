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
                       "frappe.email.inbox.set_value", "frappe.desk.calendar.update_event",
                       "frappe.client.get_password", "frappe.core.doctype.user.user.generate_keys"):
            self.refused(method, {"doc": "{}", "action": "Submit"})

    def test_users_roles_permissions_and_sign_in_stay_in_desk(self):
        perms = "frappe.core.page.permission_manager.permission_manager."
        user = "frappe.core.doctype.user.user."
        for method in (perms + "add", perms + "update", perms + "remove", perms + "reset",
                       user + "change_password", user + "impersonate", user + "bulk_add_roles",
                       user + "set_first_password", user + "reset_password", "some.module.impersonate",
                       "frappe.core.api.user_invitation.invite_by_email", "crm.api.invite_by_email",
                       "crm.api.user.update_user_role", "crm.api.user.add_existing_users",
                       "frappe.core.doctype.user_permission.user_permission.add_user_permissions",
                       "erpnext.setup.doctype.employee.employee.create_user",
                       "frappe.contacts.doctype.contact.contact.invite_user",
                       "frappe.email.doctype.email_account.email_account.set_email_password",
                       "frappe.twofactor.reset_otp_secret", "frappe.integrations.oauth2.approve"):
            self.assertIn("Desk", self.refused(method, {"user": "x"}))
            self.refused(MAPPER, {"method": method, "source_name": "X"})

    def test_reading_who_has_which_role_still_works(self):
        for method in ("frappe.core.page.permission_manager.permission_manager.get_permissions",
                       "frappe.core.page.permission_manager.permission_manager.get_users_with_role",
                       "frappe.core.doctype.user.user.get_all_roles", "some.module.update"):
            with self.subTest(method=method):
                self.run_method(method, {"role": "Sales User"})
        self.assertEqual(self.client.call_method.call_count, 4)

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

    def test_one_dispatcher_cannot_hide_inside_another(self):
        self.refused("frappe.model.mapper.map_docs", {
            "method": MAPPER, "source_names": '["frappe.client.submit"]', "target_doc": "{}"})

    def test_the_question_names_the_document_and_its_method(self):
        for kwargs in ({"method": "fetch", "dt": "Sales Invoice", "dn": "SI-1"},
                       {"method": "fetch", "docs": '{"doctype": "Sales Invoice", "name": "SI-1"}'}):
            self.assertIn("fetch on Sales Invoice SI-1", self.refused("run_doc_method", kwargs, confirm=False))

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
        for doctype in ("../method/frappe.desk.form.save.savedocs", "Sales Invoice/SI-1"):
            with self.assertRaises(ValueError):
                client.create_document(doctype, {"run_method": "submit"})
        with self.assertRaises(ValueError):
            client.update_document("..", "method/frappe.desk.form.save.savedocs", {})
        client._request.assert_not_called()

    def test_the_body_cannot_name_another_method(self):
        client = frappe_client.FrappeClient.__new__(frappe_client.FrappeClient)
        client.mode, client.session = "full", MagicMock()
        body = {"cmd": "frappe.client.cancel", "doctype": "Sales Invoice", "name": "SI-1"}
        for call in (lambda: client.call_method("a.b", body), lambda: client.get_method("a.b", body),
                     lambda: client.create_document("ToDo", body),
                     lambda: client.update_document("ToDo", "T", body)):
            with self.assertRaises(ValueError):
                call()
        client.session.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
