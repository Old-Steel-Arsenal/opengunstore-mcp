"""Marketing tools (tools/marketing.py). Fully mocked, like the rest of the suite: the POS endpoints each tool
calls and with which verb, the confirm gate on every write, argument checks before any call, and that none
is on the read-only surface."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from gunstore_mcp import modes
from gunstore_mcp.safety import WriteRefused
from gunstore_mcp.tools import marketing

API = "ffl_core.api.marketing."


class _MCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class MarketingTools(unittest.TestCase):
    def setUp(self):
        mcp = _MCP()
        marketing.register(mcp)
        self.t = mcp.tools
        self.client = MagicMock()
        patcher = patch.object(marketing, "get_client", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_fourteen_tools_and_none_on_the_read_only_surface(self):
        self.assertEqual(set(self.t), {"marketing_find", "marketing_contact", "marketing_tags", "marketing_consent",
                                       "marketing_requests", "marketing_template", "marketing_campaign",
                                       "marketing_import", "marketing_overview", "marketing_arrivals",
                                       "marketing_contacts_bulk", "marketing_settings", "marketing_automation",
                                       "marketing_tag_manage"})
        self.assertFalse(set(self.t) & set(modes.CPA_TOOL_NAMES))

    def test_every_write_needs_confirm(self):
        for tool, kwargs in (("marketing_tags", {"contact": "a@b.com", "add": ["vip"]}),
                             ("marketing_consent", {"contact": "a@b.com", "action": "subscribe", "channel": "phone"}),
                             ("marketing_consent", {"contact": "a@b.com", "action": "unsubscribe"}),
                             ("marketing_requests", {"action": "close", "request": "MR-1"})):
            with self.assertRaises(WriteRefused, msg=tool):
                self.t[tool](**kwargs)
        self.assertFalse(self.client.mock_calls)

    def test_reads_are_get_calls_with_capped_limits(self):
        self.t["marketing_find"](tag="new-arrivals", status="Subscribed", limit=5000, start=-3)
        self.client.get_method.assert_called_with(API + "find_contacts", {
            "email": None, "name": None, "tag": "new-arrivals", "status": "Subscribed", "source": None,
            "limit": 200, "start": 0})
        self.t["marketing_contact"]("a@b.com", events=0)
        self.client.get_method.assert_called_with(API + "contact_card", {"contact": "a@b.com", "events": 1})
        self.t["marketing_requests"](contact="a@b.com", status="all")
        self.client.get_method.assert_called_with(API + "list_requests", {
            "status": "all", "kind": None, "contact": "a@b.com", "item": None, "limit": 50, "start": 0})
        self.assertFalse(self.client.call_method.called)

    def test_writes_go_to_the_rule_keeping_endpoints(self):
        self.t["marketing_tags"]("a@b.com", add=[" vip ", ""], remove=["old"], confirm=True)
        self.client.call_method.assert_called_with(API + "tag_contact",
                                                   {"contact": "a@b.com", "add": ["vip"], "remove": ["old"]})
        self.t["marketing_consent"]("a@b.com", "subscribe", channel="in store", note="clipboard", confirm=True)
        self.client.call_method.assert_called_with(API + "record_consent",
                                                   {"contact": "a@b.com", "channel": "in store", "note": "clipboard"})
        self.t["marketing_consent"]("a@b.com", "unsubscribe", note="asked", confirm=True)
        self.client.call_method.assert_called_with(API + "unsubscribe", {"contact": "a@b.com", "reason": "asked"})
        self.t["marketing_requests"]("close", request="MR-1", confirm=True)
        self.client.call_method.assert_called_with(API + "close_request", {"request": "MR-1"})
        self.assertFalse(self.client.update_document.called, "no raw field writes")

    def test_bad_arguments_are_refused_before_any_call(self):
        for tool, kwargs in (("marketing_tags", {"contact": "a@b.com", "confirm": True}),
                             ("marketing_tags", {"contact": "a@b.com", "add": ["x"], "remove": ["x"], "confirm": True}),
                             ("marketing_consent", {"contact": "a@b.com", "action": "subscribe", "confirm": True}),
                             ("marketing_consent", {"contact": "a@b.com", "action": "unsubscribe", "channel": "x",
                                                    "confirm": True}),
                             ("marketing_requests", {"action": "close", "confirm": True}),
                             ("marketing_requests", {"action": "list", "request": "MR-1"})):
            with self.assertRaises(ValueError, msg=f"{tool} {kwargs}"):
                self.t[tool](**kwargs)
        self.assertFalse(self.client.mock_calls)

    def test_tag_manage_renames_or_deletes_through_the_endpoint_with_confirm(self):
        with self.assertRaises(WriteRefused):
            self.t["marketing_tag_manage"]("old-tag", to="new-tag")
        for kwargs in ({"tag": " "}, {"tag": "same", "to": "same"}, {"tag": "old-tag", "to": " "}):
            with self.assertRaises(ValueError):
                self.t["marketing_tag_manage"](confirm=True, **kwargs)
        self.assertFalse(self.client.mock_calls)
        self.t["marketing_tag_manage"](" old-tag ", to=" new-tag ", confirm=True)
        self.client.call_method.assert_called_with(API + "manage_tag", {"tag": "old-tag", "to": "new-tag"})
        self.t["marketing_tag_manage"]("old-tag", confirm=True)
        self.client.call_method.assert_called_with(API + "manage_tag", {"tag": "old-tag"})

    # ── bulk, resubscribe, settings and automatic emails ─────────────────────────────────────────────────

    def test_admin_writes_need_confirm(self):
        for tool, kwargs in (("marketing_consent", {"contact": "a@b.com", "action": "resubscribe", "note": "asked"}),
                             ("marketing_contacts_bulk", {"action": "tag", "contacts": ["a@b.com"], "add": ["vip"]}),
                             ("marketing_contacts_bulk", {"action": "unsubscribe", "contacts": ["a@b.com"]}),
                             ("marketing_settings", {"action": "save", "values": {"track_opens": 1}}),
                             ("marketing_settings", {"action": "test_email"}),
                             ("marketing_automation", {"action": "set_mode", "key": "welcome", "mode": "Live"}),
                             ("marketing_automation", {"action": "save", "values": {"label": "Thanks"}}),
                             ("marketing_automation", {"action": "save", "key": "custom-thanks", "values": {"delay_days": 2}}),
                             ("marketing_automation", {"action": "delete", "key": "custom-thanks"})):
            with self.assertRaises(WriteRefused, msg=f"{tool} {kwargs}"):
                self.t[tool](**kwargs)
        self.assertFalse(self.client.mock_calls)

    def test_resubscribe_needs_a_reason_and_goes_to_its_endpoint(self):
        with self.assertRaises(ValueError):
            self.t["marketing_consent"]("a@b.com", "resubscribe", note=" ", confirm=True)
        self.t["marketing_consent"]("a@b.com", "resubscribe", note=" asked in store ", confirm=True)
        self.client.call_method.assert_called_with(API + "resubscribe", {"contact": "a@b.com", "reason": "asked in store"})

    def test_bulk_goes_to_the_all_or_nothing_endpoints(self):
        self.t["marketing_contacts_bulk"]("tag", [" a@b.com ", ""], add=["vip"], remove=["old"], confirm=True)
        self.client.call_method.assert_called_with(API + "tag_contacts",
                                                   {"contacts": ["a@b.com"], "add": ["vip"], "remove": ["old"]})
        self.t["marketing_contacts_bulk"]("unsubscribe", ["a@b.com", "c@d.com"], confirm=True)
        self.client.call_method.assert_called_with(API + "unsubscribe_contacts", {"contacts": ["a@b.com", "c@d.com"]})
        for kwargs in ({"action": "tag", "contacts": ["a@b.com"]},
                       {"action": "tag", "contacts": ["a@b.com"], "add": ["x"], "remove": ["x"]},
                       {"action": "unsubscribe", "contacts": ["a@b.com"], "add": ["x"]},
                       {"action": "unsubscribe", "contacts": []},
                       {"action": "unsubscribe", "contacts": [f"{i}@b.com" for i in range(501)]}):
            self.client.reset_mock()
            with self.assertRaises(ValueError, msg=kwargs):
                self.t["marketing_contacts_bulk"](confirm=True, **kwargs)
            self.assertFalse(self.client.mock_calls)

    def test_settings_save_only_the_editable_fields(self):
        with self.assertRaises(ValueError):
            self.t["marketing_settings"]("save", {"sns_confirmed_at": "2026-01-01"}, confirm=True)
        with self.assertRaises(ValueError):
            self.t["marketing_settings"]("save", {"automations": []}, confirm=True)
        self.assertFalse(self.client.mock_calls)
        self.t["marketing_settings"]("save", {"enabled": 0}, confirm=True)
        self.client.update_document.assert_called_with("Marketing Settings", "Marketing Settings", {"enabled": 0})
        self.t["marketing_settings"]("test_email", confirm=True)
        self.client.call_method.assert_called_with("ffl_core.api.marketing_mail.send_test_email", {})

    def test_settings_get_joins_the_page_state(self):
        self.client.get_document.return_value = {"enabled": 1}
        self.client.get_method.return_value = {"connected": True, "automations": []}
        out = self.t["marketing_settings"]()
        self.assertEqual(out, {"settings": {"enabled": 1}, "connected": True, "automations": []})
        self.assertFalse(self.client.update_document.called)

    def test_set_mode_goes_to_the_pos_one_row_by_key(self):
        self.t["marketing_automation"]("set_mode", key="reviews", mode="Dry run", confirm=True)
        self.client.call_method.assert_called_with("ffl_core.api.marketing_automations.set_mode",
                                                   {"key": "reviews", "mode": "Dry run"})
        self.assertFalse(self.client.update_document.called)

    def test_the_raw_writer_cannot_touch_the_settings_rows_or_stamps(self):
        from gunstore_mcp.safety import check_fields_writable
        for field in ("automations", "sns_confirmed_at", "sns_confirmed_topic"):
            with self.assertRaises(WriteRefused, msg=field):
                check_fields_writable("Marketing Settings", {field: None})

    def test_custom_emails_are_made_changed_and_deleted_by_their_fields(self):
        self.t["marketing_automation"]("save", values={"label": "Thanks", "trigger": "Store purchase",
                                                       "template": "thanks"}, confirm=True)
        self.client.create_document.assert_called_with("Marketing Custom Email", {
            "label": "Thanks", "trigger": "Store purchase", "template": "thanks"})
        self.t["marketing_automation"]("save", key="custom-thanks", values={"delay_days": 3}, confirm=True)
        self.client.update_document.assert_called_with("Marketing Custom Email", "custom-thanks", {"delay_days": 3})
        self.t["marketing_automation"]("delete", key="custom-thanks", confirm=True)
        self.client.delete_document.assert_called_with("Marketing Custom Email", "custom-thanks")
        self.client.reset_mock()
        for kwargs in ({"action": "save", "values": {"key": "x"}},
                       {"action": "save", "values": {"label": "x"}, "mode": "Live"},
                       {"action": "get"}, {"action": "delete"},
                       {"action": "get", "key": "custom-thanks", "values": {"delay_days": 3}},
                       {"action": "set_mode", "key": "welcome"},
                       {"action": "list", "key": "welcome"}):
            with self.assertRaises(ValueError, msg=kwargs):
                self.t["marketing_automation"](confirm=True, **kwargs)
        self.assertFalse(self.client.mock_calls)

CAMP = "ffl_core.api.marketing_campaigns."


class CampaignTools(unittest.TestCase):
    def setUp(self):
        mcp = _MCP()
        marketing.register(mcp)
        self.t = mcp.tools
        self.client = MagicMock()
        patcher = patch.object(marketing, "get_client", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_template_reads_and_preview_never_need_confirm(self):
        self.t["marketing_template"]("list", search="x", limit=9999)
        self.client.get_method.assert_called_with(CAMP + "template_list", {"search": "x", "limit": 200, "start": 0})
        self.t["marketing_template"]("get", template="deals")
        self.client.get_method.assert_called_with(CAMP + "template_get", {"template": "deals"})
        self.t["marketing_template"]("preview", subject="Hi", body="<p>x</p>", contact="a@example.com")
        self.client.call_method.assert_called_with(CAMP + "template_preview", {
            "subject": "Hi", "body": "<p>x</p>", "contact": "a@example.com"})

    def test_template_writes_need_confirm_and_omit_what_was_not_given(self):
        for kw in ({"action": "save", "template": "t", "subject": "s", "body": "b"},
                   {"action": "test", "template": "t"}):
            with self.assertRaises(WriteRefused):
                self.t["marketing_template"](**kw)
        self.assertFalse(self.client.mock_calls)
        self.t["marketing_template"]("save", template="t", preheader="", confirm=True)
        self.client.call_method.assert_called_with(CAMP + "template_save", {"template": "t", "preheader": ""})
        self.t["marketing_template"]("test", template="t", confirm=True)
        self.client.call_method.assert_called_with(CAMP + "template_test", {"template": "t"})

    def test_campaign_reads_are_gets_without_confirm(self):
        self.t["marketing_campaign"]("list", status="Sent", limit=0)
        self.client.get_method.assert_called_with(CAMP + "campaign_list", {"status": "Sent", "limit": 20, "start": 0})
        for action in ("get", "audience", "preview", "stats"):
            self.t["marketing_campaign"](action, campaign="c1")
            self.client.get_method.assert_called_with(CAMP + f"campaign_{action}", {"campaign": "c1"})
        self.assertFalse(self.client.call_method.called)

    def test_preview_hands_back_the_pos_code_under_the_name_send_takes(self):
        # The keys campaign_preview returns at the POS; the code is `confirm` there.
        pos = {"campaign": "c1", "status": "Draft", "scheduled_at": None, "recipients": 2, "sample": [],
               "by_source": {}, "by_consent_channel": {}, "skipped": {}, "subject": "Hi", "to": "a@example.com",
               "html": "<p>x</p>", "text": "x", "in_flight": [], "cannot_send": None, "confirm": "ab12"}
        self.client.get_method.return_value = dict(pos)
        out = self.t["marketing_campaign"]("preview", campaign="c1")
        self.assertEqual(out["code"], "ab12")
        self.assertNotIn("confirm", out)
        self.assertEqual({k: v for k, v in out.items() if k != "code"}, {k: v for k, v in pos.items() if k != "confirm"})
        # The other reads come back as the POS gave them.
        for action in ("get", "audience", "stats"):
            self.assertEqual(self.t["marketing_campaign"](action, campaign="c1"), pos)

    def test_only_save_takes_what_changes_a_campaign(self):
        changes = ({"template": "t"}, {"variables": {"a": 1}}, {"all_subscribed": False}, {"include_tags": []},
                   {"exclude_tags": ["dealers"]}, {"not_opened": "c0"}, {"scheduled_at": ""}, {"utm_campaign": "x"},
                   {"title": "Spring sale"})
        for action in ("get", "audience", "preview", "stats", "test", "send", "schedule", "back_to_draft", "pause",
                       "resume", "cancel"):
            for change in changes:
                with self.subTest(action=action, change=change), self.assertRaises(ValueError):
                    self.t["marketing_campaign"](action, campaign="c1", code="ab12", confirm=True, **change)
        self.assertFalse(self.client.mock_calls)

    def test_every_campaign_write_needs_confirm(self):
        for action in ("save", "test", "pause", "resume", "cancel", "back_to_draft"):
            with self.assertRaises(WriteRefused, msg=action):
                self.t["marketing_campaign"](action, campaign="c1", **({"template": "t"} if action == "save" else {}))
        for action in ("send", "schedule"):
            with self.assertRaises(WriteRefused, msg=action):
                self.t["marketing_campaign"](action, campaign="c1", code="abc")
        self.assertFalse(self.client.mock_calls)

    def test_send_and_schedule_forward_the_code_as_the_pos_confirm(self):
        for action in ("send", "schedule"):
            self.t["marketing_campaign"](action, campaign="c1", code=" abc123 ", confirm=True)
            self.client.call_method.assert_called_with(CAMP + f"campaign_{action}",
                                                       {"campaign": "c1", "confirm": "abc123"})

    def test_save_cleans_tags_and_keeps_empty_lists_as_clears(self):
        self.t["marketing_campaign"]("save", campaign="c1", template="t", include_tags=[" vip ", ""],
                                     exclude_tags=[], all_subscribed=False, variables={"a": 1}, confirm=True)
        self.client.call_method.assert_called_with(CAMP + "campaign_save", {
            "campaign": "c1", "template": "t", "variables": {"a": 1}, "all_subscribed": False,
            "include_tags": ["vip"], "exclude_tags": []})

    def test_save_makes_a_campaign_from_its_title_without_a_key(self):
        self.t["marketing_campaign"]("save", title="Spring sale", template="t", include_tags=["vip"], confirm=True)
        self.client.call_method.assert_called_with(CAMP + "campaign_save", {
            "title": "Spring sale", "template": "t", "include_tags": ["vip"]})
        self.client.reset_mock()
        with self.assertRaises(ValueError):
            self.t["marketing_campaign"]("save", title=" ", template="t", confirm=True)
        self.assertFalse(self.client.mock_calls)

    def test_state_changes_go_to_their_endpoints(self):
        for action in ("test", "pause", "resume", "cancel", "back_to_draft"):
            self.t["marketing_campaign"](action, campaign="c1", confirm=True)
            self.client.call_method.assert_called_with(CAMP + f"campaign_{action}", {"campaign": "c1"})

    def test_bad_campaign_and_template_arguments_are_refused_before_any_call(self):
        for tool, kwargs in (("marketing_campaign", {"action": "get"}),
                             ("marketing_campaign", {"action": "send", "campaign": "c1", "confirm": True}),
                             ("marketing_campaign", {"action": "schedule", "campaign": "c1", "code": " ",
                                                     "confirm": True}),
                             ("marketing_campaign", {"action": "cancel", "campaign": "c1", "code": "x",
                                                     "confirm": True}),
                             ("marketing_campaign", {"action": "list", "campaign": "c1"}),
                             ("marketing_template", {"action": "get"}),
                             ("marketing_template", {"action": "list", "template": "t"}),
                             ("marketing_template", {"action": "save", "confirm": True}),
                             ("marketing_import", {"contacts": [], "dry_run": False, "confirm": True})):
            with self.assertRaises(ValueError, msg=f"{tool} {kwargs}"):
                self.t[tool](**kwargs)
        self.assertFalse(self.client.mock_calls)

    def test_import_is_a_dry_run_unless_asked_and_confirmed(self):
        rows = [{"email": "a@example.com", "first_name": "A"}, "b@example.com"]
        self.t["marketing_import"](rows, tags=[" show "], consent_channel="sign-up sheet", source="show")
        self.client.call_method.assert_called_with(API + "import_contacts", {
            "contacts": rows, "tags": ["show"], "consent_channel": "sign-up sheet", "source": "show", "dry_run": 1},
            timeout=marketing._IMPORT_TIMEOUT)
        with self.assertRaises(WriteRefused):
            self.t["marketing_import"](rows, dry_run=False)
        self.assertEqual(self.client.call_method.call_count, 1)
        self.t["marketing_import"](rows, dry_run=False, confirm=True)
        self.assertEqual(self.client.call_method.call_args.args[1]["dry_run"], 0)
        # Longer than the client's usual wait: the POS writes a long list in one request.
        self.assertGreaterEqual(self.client.call_method.call_args.kwargs["timeout"], 120)

    def test_overview_caps_the_campaign_count(self):
        self.t["marketing_overview"](campaigns=0)
        self.client.get_method.assert_called_with(API + "overview", {"campaigns": 1})
        self.t["marketing_overview"](campaigns=9999)
        self.client.get_method.assert_called_with(API + "overview", {"campaigns": 200})

    def test_arrivals_reads_are_gets_and_its_writes_need_confirm(self):
        arrivals = "ffl_core.api.marketing_arrivals."
        self.t["marketing_arrivals"]()
        self.client.get_method.assert_called_with(arrivals + "overview", {})
        self.t["marketing_arrivals"]("list", coupon="EXAMPLE20")
        self.client.get_method.assert_called_with(arrivals + "overview", {"coupon": "EXAMPLE20"})
        self.t["marketing_arrivals"]("list", query="mosin", page=2)
        self.client.get_method.assert_called_with(arrivals + "overview", {"query": "mosin", "page": 2})
        self.t["marketing_arrivals"]("list", query="")
        self.client.get_method.assert_called_with(arrivals + "overview", {})
        self.t["marketing_arrivals"]("list", dropship=True)
        self.client.get_method.assert_called_with(arrivals + "overview", {"dropship": 1})
        self.t["marketing_arrivals"]("recipients", product_ids=[101, 102])
        self.client.get_method.assert_called_with(arrivals + "recipients", {"product_ids": [101, 102]})
        # No products named is none, however it is said.
        self.t["marketing_arrivals"]("recipients", product_ids=[])
        self.client.get_method.assert_called_with(arrivals + "recipients", {})
        for kwargs in ({"action": "create", "product_ids": [101]},):
            with self.assertRaises(WriteRefused):
                self.t["marketing_arrivals"](**kwargs)
        self.assertFalse(self.client.call_method.called)
        self.t["marketing_arrivals"]("create", product_ids=[101, 102], coupon="EXAMPLE20", confirm=True)
        self.client.call_method.assert_called_with(arrivals + "create_campaign",
                                                   {"product_ids": [101, 102], "coupon": "EXAMPLE20"})
        self.t["marketing_arrivals"]("create", product_ids=[101], dropship=True, confirm=True)
        self.client.call_method.assert_called_with(arrivals + "create_campaign", {"product_ids": [101], "dropship": 1})
        self.t["marketing_arrivals"]("create", product_ids=[101], title="Holiday picks", subject="Picked for you",
                                     headline="Gift ideas.", confirm=True)
        self.client.call_method.assert_called_with(arrivals + "create_campaign",
                                                   {"product_ids": [101], "title": "Holiday picks",
                                                    "subject": "Picked for you", "headline": "Gift ideas."})

    def test_bad_arrivals_arguments_are_refused_before_any_call(self):
        for kwargs in ({"action": "create", "confirm": True}, {"action": "create", "product_ids": [], "confirm": True},
                       {"action": "clear", "confirm": True}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                self.t["marketing_arrivals"](**kwargs)
        self.assertFalse(self.client.mock_calls)


if __name__ == "__main__":
    unittest.main()


class TestListArgumentsOnGet(unittest.TestCase):
    """The real client, with only the HTTP send replaced: what the POS would find in the query string."""

    def test_a_list_reaches_the_pos_whole(self):
        import json
        from urllib.parse import parse_qs, urlsplit

        import requests

        from gunstore_mcp.frappe_client import FrappeClient

        client = FrappeClient.__new__(FrappeClient)
        client._cpa_check_method = lambda method: None
        client._request = MagicMock()
        client.get_method("ffl_core.api.marketing_arrivals.recipients", {"product_ids": [101, 102], "coupon": None})
        params = client._request.call_args.kwargs["params"]
        query = parse_qs(urlsplit(requests.Request("GET", "https://pos.example.com/x", params=params).prepare().url).query)
        # One value under the name, as Frappe reads it, holding every id.
        self.assertEqual(list(query), ["product_ids"])
        self.assertEqual(len(query["product_ids"]), 1)
        self.assertEqual(json.loads(query["product_ids"][0]), [101, 102])

