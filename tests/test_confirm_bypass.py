"""No path through the generic tools submits or cancels a document without the user's yes."""
import os
import unittest
from unittest.mock import MagicMock, patch

from gunstore_mcp import config, frappe_client, safety
from gunstore_mcp.modes import listing
from gunstore_mcp.safety import WriteRefused
from gunstore_mcp.tools import generic

MAPPER = "frappe.model.mapper.make_mapped_doc"


CREDS = {"FRAPPE_BASE_URL": "http://pos.invalid", "FRAPPE_API_KEY": "k", "FRAPPE_API_SECRET": "s"}


def use_default_config(test):
    """The built-in write denylist, whatever the developer's own .env says."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FRAPPE_", "GUNSTORE_MCP_"))}
    for p in (patch.dict(os.environ, {**env, **CREDS}, clear=True), patch.object(config, "_config", None),
              patch.object(config, "_load_env", lambda: None)):
        p.start()
        test.addCleanup(p.stop)


class FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        return lambda fn: self.tools.setdefault(fn.__name__, fn)


class Bypass(unittest.TestCase):
    def setUp(self):
        use_default_config(self)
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
                # An "update" of an unknown module is not refused; like any write, it asks first.
                self.run_method(method, {"role": "Sales User"}, confirm=method.endswith(".update"))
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


class AsksUnlessProvenReadOnly(unittest.TestCase):
    """frappe_run_method asks for every method it cannot tell is a read."""

    WRITES = (
        "erpnext.setup.doctype.company.company.create_transaction_deletion_request",
        "ffl_core.api.marketing_campaigns.campaign_send",
        "ffl_core.api.marketing_campaigns.campaign_resume",
        "ffl_core.api.marketing_automations.set_mode",
        "osa_dropship.pending_order.place_order",
        "ffl_core.api.crm.override_hold",
        "osa_ai.api.form_check.override",
        "ffl_core.api.merge_tickets.merge_tickets",
        "ffl_core.preorder.open_payment",
        "osa_consignment.api.consignment_in.connect_consignor",
        "some_new_extension.api.do_something",
        # Named like a read, but they save.
        "osa_range.api.board.check_in",
        "ffl_integrations.atf.ez_check.lookup_and_create",
        "ffl_core.membership.get_memberships",
        "erpnext.controllers.item_variant.get_variant",
        "crm.fcrm.doctype.erpnext_crm_settings.erpnext_crm_settings.get_quotation_url",
        "some_app.api.get_or_create_customer",
    )
    READS = (
        "ffl_core.api.manual_order.get_customer_tax_status",
        "ffl_core.api.manual_order.list_pending_dispositions",
        "ffl_core.customer_flags.find_possible_duplicates",
        "frappe.client.get",
        "ffl_integrations.atf.search.search",
        "ffl_core.agreements.agreements_for_sale",
        "ffl_core.api.crm.deal_customer_summary",
        "ffl_core.api.trade_in.seller_defaults",
        "ffl_integrations.payments.api.card_tender_mode",
    )

    def setUp(self):
        mcp = FakeMCP()
        generic.register(mcp)
        self.tools = mcp.tools
        self.client = MagicMock()
        self.http = {}  # what the action catalog says of a method
        self.client.call_method.side_effect = self.call
        self.ran = []
        self.client.get_method.side_effect = lambda method, params: self.ran.append(method)
        generic._VERB_CACHE.clear()
        self.addCleanup(generic._VERB_CACHE.clear)
        p = patch.object(generic, "get_client", return_value=self.client)
        p.start()
        self.addCleanup(p.stop)

    def call(self, method, kwargs=None):
        if method == generic._ACTION_CATALOG:
            wanted = [kwargs["method"]] if kwargs.get("method") else list(self.http)
            return [{"method": m, "http": self.http[m]} for m in wanted if m in self.http]
        self.ran.append(method)

    def asks(self, method, kwargs=None):
        """Did the call stop at the user's yes, with nothing run?"""
        self.ran.clear()
        try:
            self.tools["frappe_run_method"](method, kwargs)
        except WriteRefused as e:
            self.assertIn("confirm=true", str(e))
            self.assertEqual(self.ran, [])
            return True
        self.assertEqual(self.ran, [method])
        return False

    def test_a_write_under_any_name_asks(self):
        for method in self.WRITES:
            with self.subTest(method=method):
                self.assertTrue(self.asks(method))

    def test_a_read_stays_silent(self):
        for method in self.READS:
            with self.subTest(method=method):
                self.assertFalse(self.asks(method))

    def test_the_catalog_proves_a_get_only_method_a_read(self):
        self.http = {"app.mod.board_state": ["GET"], "app.mod.board_move": ["GET", "POST"],
                     "app.mod.cancel_list": ["GET"]}
        self.assertFalse(self.asks("app.mod.board_state"))
        self.assertTrue(self.asks("app.mod.board_move"))
        self.assertTrue(self.asks("app.mod.cancel_list"))  # a consequential verb always asks

    def test_a_write_run_through_a_mapper_asks(self):
        for method in self.WRITES:
            with self.subTest(method=method):
                self.assertTrue(self.asks(MAPPER, {"method": method, "source_name": "X"}))

    def test_the_listing_says_the_same(self):
        self.http = {m: ["POST"] for m in (*self.WRITES, *self.READS)} | {"app.mod.board_state": ["GET"]}
        rows = {r["method"]: r["confirm"] for r in self.tools["list_pos_actions"](limit=100)["actions"]}
        self.assertEqual(rows, {m: self.asks(m) for m in self.http})

    def test_building_a_list_asks_without_a_call_to_the_pos(self):
        token = listing.set(True)
        self.addCleanup(listing.reset, token)
        with self.assertRaises(safety.ConfirmationNeeded):
            self.tools["frappe_run_method"]("ffl_core.api.receive_goods.create_item", {"item_code": "X"})
        self.assertEqual(self.client.mock_calls, [])


class RolesAndPermissions(unittest.TestCase):
    """Who may do what is changed in Desk: no path here does it, with or without a yes."""

    def setUp(self):
        use_default_config(self)
        mcp = FakeMCP()
        generic.register(mcp)
        self.tools = mcp.tools
        self.client = MagicMock()
        p = patch.object(generic, "get_client", return_value=self.client)
        p.start()
        self.addCleanup(p.stop)

    def refused(self, tool, *args, **kwargs):
        with self.subTest(tool=tool, args=args), self.assertRaises(WriteRefused) as e:
            self.tools[tool](*args, **kwargs)
        self.assertNotIn("confirm=true", str(e.exception))
        self.assertIn("Desk", str(e.exception))
        self.assertEqual(self.client.mock_calls, [])

    def test_no_document_that_grants_access_is_writable(self):
        for doctype in ("User", "Role", "Role Profile", "Module Profile", "User Permission", "User Type",
                        "Has Role", "User Role Profile", "Custom Role", "Custom DocPerm",
                        "Role Permission for Page and Report", "User Invitation", "CRM Invitation",
                        "OAuth Client"):
            self.refused("frappe_create_document", doctype, {"role": "System Manager"})
            self.refused("frappe_update_document", doctype, "X", {"roles": [{"role": "System Manager"}]})
            self.refused("frappe_delete_document", doctype, "X", confirm=True)
            self.refused("frappe_run_method", "run_doc_method",
                         {"dt": doctype, "dn": "X", "method": "replicate_role"}, confirm=True)
            self.refused("frappe_run_method", "run_doc_method",
                         {"docs": {"doctype": doctype, "name": "X"}, "method": "reset_roles"}, confirm=True)

    def test_no_method_that_grants_access_runs(self):
        manager = "frappe.core.page.permission_manager.permission_manager."
        for method in ("crm.api.user.update_user_role", "crm.api.user.add_existing_users",
                       "crm.api.user.remove_crm_roles_from_user", "crm.api.invite_by_email",
                       "frappe.core.api.user_invitation.invite_by_email",
                       "frappe.core.api.user_invitation.resend_invitation",
                       "frappe.core.doctype.user.user.bulk_add_roles",
                       "frappe.core.doctype.user.user.bulk_remove_roles",
                       "frappe.core.doctype.user_permission.user_permission.add_user_permissions",
                       "frappe.core.doctype.user_permission.user_permission.clear_user_permissions",
                       manager + "add", manager + "update", manager + "remove", manager + "reset"):
            self.refused("frappe_run_method", method, {"role": "System Manager"}, confirm=True)
            self.refused("frappe_run_method", MAPPER, {"method": method, "source_name": "X"}, confirm=True)

    def test_who_holds_a_role_can_still_be_read(self):
        self.tools["frappe_run_method"](
            "frappe.core.page.permission_manager.permission_manager.get_users_with_role", {"role": "X"})
        self.assertTrue(self.client.call_method.called)


class LoginSecrets(unittest.TestCase):
    """A login's secret is never issued into the conversation, nor returned by a method."""

    def setUp(self):
        use_default_config(self)
        mcp = FakeMCP()
        generic.register(mcp)
        self.run_method = mcp.tools["frappe_run_method"]
        self.client = MagicMock()
        p = patch.object(generic, "get_client", return_value=self.client)
        p.start()
        self.addCleanup(p.stop)
        generic._VERB_CACHE.clear()
        self.addCleanup(generic._VERB_CACHE.clear)

    def answers(self, answer, http="POST"):
        self.client.call_method.side_effect = lambda method, kwargs=None: (
            [{"method": kwargs["method"], "http": [http]}] if method == generic._ACTION_CATALOG else answer)
        self.client.get_method.side_effect = lambda method, params: answer

    def test_nothing_that_issues_a_secret_runs(self):
        for method in ("osa_consignment.api.dealer_onboarding.issue_dealer_credentials",
                       "osa_consignment.api.consignment_in.issue_consignor_credentials",
                       "frappe.core.doctype.user.user.generate_keys", "frappe.client.get_password",
                       "frappe.utils.backups.get_backup_encryption_key"):
            with self.subTest(method=method):
                with self.assertRaises(WriteRefused) as e:
                    self.run_method(method, {"customer": "C"}, confirm=True)
                self.assertIn("Desk", str(e.exception))
        self.assertEqual(self.client.mock_calls, [])

    def test_a_secret_in_an_answer_is_withheld(self):
        answer = {"ok": True, "credentials": {"api_key": "key1", "api_secret": "s3cret"},
                  "rows": [{"user": "u", "api_secret": "s3cret"}]}
        for http in ("POST", "GET"):
            with self.subTest(http=http):
                generic._VERB_CACHE.clear()
                self.answers(answer, http)
                out = self.run_method("osa_consignment.api.dealer_onboarding.onboard_dealer", {}, confirm=True)
                self.assertNotIn("s3cret", str(out))
                self.assertIn("withheld", out["credentials"]["api_secret"])
                self.assertEqual((out["ok"], out["credentials"]["api_key"]), (True, "key1"))

    def test_an_answer_without_one_is_unchanged(self):
        for answer in ({"name": "U", "api_secret": "*****"}, {"api_secret": None}, ["a", 1], "text", None):
            with self.subTest(answer=answer):
                self.answers(answer)
                self.assertEqual(self.run_method("frappe.client.get", {}), answer)


class SignInRecords(unittest.TestCase):
    """The tokens and secrets of connector logins sit in plain fields, or are the record's name: no
    read returns one, in either mode."""

    RECORDS = ("OAuth Bearer Token", "OAuth Authorization Code", "OAuth Client")

    def client(self, mode="full"):
        client = frappe_client.FrappeClient.__new__(frappe_client.FrappeClient)
        client.mode, client.session = mode, MagicMock()
        client.base_url, client.timeout, client._headers = "http://pos.invalid", 30, {}
        client.session.request.return_value = MagicMock(status_code=200, json=lambda: {"message": []})
        return client

    def test_no_read_reaches_one(self):
        for mode in ("full", "cpa"):
            client = self.client(mode)
            for doctype in self.RECORDS:
                for call in (
                    lambda: client.list_documents(doctype, fields=["user", "refresh_token"]),
                    lambda: client.get_document(doctype, "X"),
                    lambda: client.run_report("Permitted Documents For User", {"doctype": doctype}),
                    lambda: client.call_method("frappe.desk.query_report.run", {
                        "report_name": "Permitted Documents For User",
                        "filters": '{"doctype": "%s"}' % doctype}),
                ):
                    with self.subTest(mode=mode, doctype=doctype):
                        with self.assertRaisesRegex(ValueError, "Desk"):
                            call()
            client.session.request.assert_not_called()

    def test_no_method_reaches_one(self):
        client = self.client()
        for doctype in (*self.RECORDS, "oauth client"):
            for kwargs in ({"doctype": doctype}, {"dt": doctype, "dn": "X", "method": "fetch"},
                           {"docs": '{"doctype": "%s", "name": "X"}' % doctype},
                           {"args": [{"filters": {"doctype": doctype}}]}):
                for call in (client.call_method, client.get_method):
                    with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "Desk"):
                        call("frappe.client.get_list", kwargs)
        client.session.request.assert_not_called()

    def test_their_fields_and_a_mention_of_them_stay_open(self):
        client = self.client()
        client.describe_doctype("OAuth Client")
        client.create_document("ToDo", {"description": "Revoke the OAuth Bearer Token in Desk"})
        client.list_documents("User", fields=["name"], filters=[["enabled", "=", 1]])
        self.assertTrue(client.session.request.called)

    def test_a_token_among_linked_records_is_withheld(self):
        use_default_config(self)
        mcp = FakeMCP()
        generic.register(mcp)
        client = MagicMock()
        client.call_method.return_value = {"count": 2, "docs": [
            {"doctype": "OAuth Bearer Token", "name": "live-token"}, {"doctype": "Note", "name": "N-1"}]}
        with patch.object(generic, "get_client", return_value=client), \
                patch.object(generic, "_method_verb", lambda client, method: "POST"):
            out = mcp.tools["frappe_run_method"](
                "frappe.desk.form.linked_with.get_linked_docs_to_delete",
                {"doctype": "User", "name": "sam@example.com"}, confirm=True)
        self.assertNotIn("live-token", str(out))
        self.assertIn({"doctype": "Note", "name": "N-1"}, out["docs"])


if __name__ == "__main__":
    unittest.main()
