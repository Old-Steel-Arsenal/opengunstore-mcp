"""Marketing tools: the POS's own marketing list (Marketing Contact, its consent status, tags, event log and
back-in-stock / model-alert reminder requests).

Reads: ``marketing_find``, ``marketing_contact``, ``marketing_overview``, ``marketing_requests`` / ``marketing_template`` /
``marketing_campaign`` / ``marketing_arrivals`` with the read actions. Writes need ``confirm=true``: ``marketing_tags``, ``marketing_tag_manage``, ``marketing_consent``,
``marketing_requests`` close, the writing actions of ``marketing_template`` / ``marketing_campaign``, and
``marketing_import`` once it is not a dry run. Every call goes through a POS endpoint
(``ffl_core.api.marketing``, ``ffl_core.api.marketing_campaigns`` and ``ffl_core.api.marketing_arrivals``) that keeps the marketing rules server-side: consent
only moves forward except for a manager's resubscribe with a reason, a tag is a slug. Only ``marketing_campaign`` send,
schedule and resume email customers, and only with a confirmation code from a fresh preview. A store with marketing
switched off (Marketing Settings › Enabled) refuses every call and says so.

Full surface only. A user whose only POS role is Marketing User can sign in to the full connector and use
these; the POS refuses everything else for them.
"""
from __future__ import annotations

from typing import Any, Literal

from ..frappe_client import get_client
from ..safety import check_fields_writable, require_confirm

_API = "ffl_core.api.marketing."
Status = Literal["Not Subscribed", "Subscribed", "Unsubscribed", "Bounced", "Complained"]


def _tags(value: list[str] | None) -> list[str]:
    return [t.strip() for t in value or [] if t and t.strip()]


def register(mcp: Any) -> None:
    @mcp.tool()
    def marketing_find(email: str | None = None, name: str | None = None, tag: str | None = None,
                       status: Status | None = None, source: str | None = None, limit: int = 20,
                       start: int = 0) -> Any:
        """Find marketing contacts, newest first: by part of the email, part of the first or last name, a tag
        (exact), the consent status, or where the contact first came from (a prefix: "fluentform" matches
        "fluentform:3"). Returns {total: how many match, contacts: [email, names, status, source, consent
        time and channel, status_changed_at and status_reason, customer, tags]}. Read-only."""
        return get_client().get_method(_API + "find_contacts", {
            "email": email, "name": name, "tag": tag, "status": status, "source": source,
            "limit": min(max(limit, 1), 200), "start": max(start, 0)})

    @mcp.tool()
    def marketing_contact(contact: str, events: int = 20) -> Any:
        """One marketing contact (by email): the record and its tags, whether it is suppressed (unsubscribed,
        bounced or complained: never sent marketing mail), the latest events newest first (subscribed,
        unsubscribed, requested, sent, opened, clicked, ...) and the reminder requests still Open.
        Read-only."""
        return get_client().get_method(_API + "contact_card", {"contact": contact,
                                                               "events": min(max(events, 1), 200)})

    @mcp.tool()
    def marketing_tags(contact: str, add: list[str] | None = None, remove: list[str] | None = None,
                       confirm: bool = False) -> Any:
        """Add tags to a marketing contact and take tags off it. A tag is lowercase letters, digits and
        dashes ("new-arrivals"); anything else is refused and nothing changes. Tags decide who is in an
        audience; they send nothing. Requires confirm=true."""
        add, remove = _tags(add), _tags(remove)
        if not add and not remove:
            raise ValueError("Name a tag to add or to remove.")
        if set(add) & set(remove):
            raise ValueError("A tag cannot be added and removed at once.")
        require_confirm(f"marketing_tags on {contact}", confirm)
        return get_client().call_method(_API + "tag_contact", {"contact": contact, "add": add, "remove": remove})

    @mcp.tool()
    def marketing_consent(contact: str, action: Literal["subscribe", "unsubscribe", "resubscribe"], channel: str | None = None,
                          note: str | None = None, confirm: bool = False) -> Any:
        """Change a marketing contact's consent.

        subscribe: record a consent given outside the website (channel says where: "in store", "phone";
        note is optional). Only a Not Subscribed contact moves to Subscribed; one that unsubscribed, bounced
        or complained is refused (see resubscribe).
        unsubscribe: stop marketing mail to the contact, e.g. to honour an opt-out (note is the reason,
        optional). Marketing User or a manager; a contact already bounced or complained stays as it is.
        resubscribe: put a contact that unsubscribed, bounced or complained back to Subscribed, only when the
        person themselves asked to be emailed again. A manager's; note (required) says when and how they asked.
        Who did it goes on the contact's log. Sends nothing. Requires confirm=true."""
        if action == "subscribe" and not (channel or "").strip():
            raise ValueError("subscribe needs channel: where the consent was given.")
        if action == "unsubscribe" and channel:
            raise ValueError("unsubscribe takes no channel: give the reason as note.")
        if action == "resubscribe" and (channel or not (note or "").strip()):
            raise ValueError("resubscribe takes no channel and needs note: why they may be emailed again.")
        require_confirm(f"marketing_consent {action} {contact}", confirm)
        client = get_client()
        if action == "subscribe":
            return client.call_method(_API + "record_consent", {"contact": contact, "channel": channel,
                                                                "note": note})
        if action == "resubscribe":
            return client.call_method(_API + "resubscribe", {"contact": contact, "reason": note.strip()})
        return client.call_method(_API + "unsubscribe", {"contact": contact, "reason": note})

    @mcp.tool()
    def marketing_requests(action: Literal["list", "close"] = "list", request: str | None = None,
                           status: Literal["Open", "Notified", "Closed", "all"] = "Open",
                           kind: Literal["Back in stock", "Model alert"] | None = None,
                           contact: str | None = None, item: str | None = None, limit: int = 50,
                           start: int = 0, confirm: bool = False) -> Any:
        """Back-in-stock and model-alert reminder requests: people waiting to hear about a product or a model.
        list (read-only): newest first, Open by default ("all" for every status), by kind, contact (email)
        or POS item.
        close: stop waiting on Open request *request*; it is never notified. A request already Notified or
        Closed is left as it is. Requires confirm=true."""
        client = get_client()
        if action == "list":
            if request:
                raise ValueError("list takes no request: filter by contact, item, kind or status.")
            return client.get_method(_API + "list_requests", {
                "status": status, "kind": kind, "contact": contact, "item": item,
                "limit": min(max(limit, 1), 200), "start": max(start, 0)})
        if not request:
            raise ValueError("close needs request.")
        require_confirm(f"marketing_requests close {request}", confirm)
        return client.call_method(_API + "close_request", {"request": request})

    register_campaigns(mcp)
    register_admin(mcp)


_IMPORT_TIMEOUT = 120   # the POS writes an import row by row in one request: 5000 rows outlast the usual 30 s
_CAMPAIGN_API = "ffl_core.api.marketing_campaigns."
_ARRIVALS_API = "ffl_core.api.marketing_arrivals."
_CAMPAIGN_GETS = {"get": "campaign_get", "audience": "campaign_audience", "preview": "campaign_preview",
                  "stats": "campaign_stats"}
_CAMPAIGN_POSTS = {"test": "campaign_test", "pause": "campaign_pause", "resume": "campaign_resume",
                   "cancel": "campaign_cancel", "back_to_draft": "campaign_back_to_draft"}


def _page(limit: int, start: int, default: int) -> dict:
    return {"limit": min(max(limit or default, 1), 200), "start": max(start, 0)}


def _given(**kw: Any) -> dict:
    """The arguments that were actually passed: None means "leave as it is" at the POS."""
    return {k: v for k, v in kw.items() if v is not None}


def register_campaigns(mcp: Any) -> None:
    @mcp.tool()
    def marketing_template(action: Literal["list", "get", "save", "preview", "test"] = "list",
                           template: str | None = None, subject: str | None = None, body: str | None = None,
                           preheader: str | None = None, sample: dict[str, Any] | None = None,
                           contact: str | None = None, search: str | None = None, limit: int = 50,
                           start: int = 0, confirm: bool = False) -> Any:
        """Marketing email templates (the body of a marketing email; the store's header, address and unsubscribe
        link are added around it). list / get / preview are read-only; save changes the store's templates and
        test queues one email to the signed-in user's own address only. Sends nothing to customers.


        list: latest change first; search is part of a name or subject; limit (at most 200) and start page.
        get: template (its name) with subject, preheader, body and sample values (Jinja source).
        save (needs a manager): create (new name: lowercase letters, digits, dashes, up to 60; subject and body required) or
        change template. Omitted parts stay as they are; preheader "" clears it. The POS renders it with
        sample and refuses with the list of what is wrong (untracked links, unsupported HTML or CSS, unknown
        names); links must be href="{{ track(url) }}". A campaign already confirmed keeps its own copy.
        Requires confirm=true.
        preview: render without saving or sending: a saved template, or subject / preheader / body given here
        (alone, or replacing parts of template); sample overrides the sample values; contact is the email of a
        marketing contact to render it for. Returns {subject, html, text, problems}: problems lists what
        save would refuse, empty when it would pass.
        test (needs a manager): queue the saved template (rendered with its sample values) to the signed-in user's own address,
        never to a customer; refused if that address is unsubscribed, bounced or complained. Returns {queued,
        email, status}: queued false with a status that can get mail means the POS mail queue itself holds
        an unsubscribe for that address (Email Unsubscribe). Requires confirm=true."""
        client = get_client()
        if action == "list":
            if template:
                raise ValueError("list takes no template: use search.")
            return client.get_method(_CAMPAIGN_API + "template_list", {"search": search, **_page(limit, start, 50)})
        if not template and not (action == "preview" and (body or subject)):
            raise ValueError(f"{action} needs template.")
        if action == "get":
            return client.get_method(_CAMPAIGN_API + "template_get", {"template": template})
        if action == "preview":
            return client.call_method(_CAMPAIGN_API + "template_preview", _given(
                template=template, subject=subject, preheader=preheader, body=body, sample=sample, contact=contact))
        require_confirm(f"marketing_template {action} {template}", confirm)
        if action == "test":
            return client.call_method(_CAMPAIGN_API + "template_test", {"template": template})
        return client.call_method(_CAMPAIGN_API + "template_save", _given(
            template=template, subject=subject, preheader=preheader, body=body, sample=sample))

    @mcp.tool()
    def marketing_campaign(action: Literal["list", "get", "save", "audience", "preview", "test", "send",
                                           "schedule", "back_to_draft", "pause", "resume", "cancel", "stats"] = "list",
                           campaign: str | None = None, title: str | None = None, template: str | None = None,
                           variables: dict[str, Any] | None = None, all_subscribed: bool | None = None,
                           include_tags: list[str] | None = None, exclude_tags: list[str] | None = None,
                           not_opened: str | None = None, scheduled_at: str | None = None,
                           utm_campaign: str | None = None, code: str | None = None, status: str | None = None,
                           limit: int = 20, start: int = 0, confirm: bool = False) -> Any:
        """Marketing email campaigns: one send of a template to an audience of subscribed contacts. send,
        schedule and resume EMAIL REAL CUSTOMERS. Always preview first, show the user what it returns, and
        send or schedule only with the code from that preview and the user's yes. list / get / audience /
        preview / stats are read-only.


        Flow: save a draft, preview, show the user recipients, skipped (by reason), in_flight (other campaigns
        still sending that may reach the same people), cannot_send and the rendered email, then send, or
        schedule when the campaign has a scheduled_at. Any change to the campaign or its template after the
        preview voids the code: preview again.
        list: latest change first, each with its numbers; status = Draft, Scheduled, Sending, Paused, Sent or
        Cancelled; limit (at most 200) and start page.
        get / stats / audience: one campaign (campaign is its key): its state and numbers / counts of what
        was sent, skipped, opened, clicked, bounced, complained / who it would reach now, by source and
        consent channel, with the contacts skipped and why.
        save: create a draft (title: its name, as staff see it; template required; the POS makes its key from
        the title and the date and returns it as campaign) or change one (campaign = its key; title renames
        it); only a draft's sending fields can change. Omitted arguments stay as they are, ""
        or [] clears one. The audience is subscribed contacts with any of include_tags, or everyone with
        all_subscribed, minus exclude_tags; not_opened is another campaign key (only those it was sent to who
        did not open it; refused when that campaign's opens were not recorded). scheduled_at is ISO 8601 (no offset = the store's time); leave it empty to send on
        confirmation. variables are the values the template uses. Sends nothing. Requires confirm=true.
        preview: the audience, the email as its first recipient gets it, in_flight, cannot_send (why a send
        would be refused now, null if none) and code (null unless a draft). Sends nothing.
        test: queue the campaign's email to the signed-in user's own address only, never to customers; can be
        repeated; answers like marketing_template test. Requires confirm=true.
        send: a draft with NO scheduled_at goes out now. Needs code. A campaign with a send time can only be
        scheduled. Requires confirm=true and a manager.
        schedule: a draft with a future scheduled_at is queued for that time; the audience is read then. Needs
        code. Requires confirm=true and a manager.
        back_to_draft: take a Scheduled campaign off the schedule so it can be changed; nothing is sent, and
        sending or scheduling it again needs a new preview and code. Needs a manager. Requires confirm=true.
        pause: stop queueing a Sending campaign (mail already queued still goes out). resume: continue a
        Paused one, emailing the people not yet reached; needs a manager. cancel: NOT RECOVERABLE; a draft,
        scheduled or paused campaign is cancelled (pause a Sending one first: it is refused otherwise); mail already queued still
        goes out; needs a manager. Each requires confirm=true.
        The POS refuses what the campaign state or its settings do not allow (bounce and complaint feeds not
        connected, mail not set up, wrong status); its reason comes back as written."""
        client = get_client()
        if action == "list":
            if campaign:
                raise ValueError("list takes no campaign: filter by status.")
            return client.get_method(_CAMPAIGN_API + "campaign_list", {"status": status, **_page(limit, start, 20)})
        if not campaign and not (action == "save" and (title or "").strip()):
            raise ValueError("save needs campaign (to change one) or title (to make one)." if action == "save"
                             else f"{action} needs campaign.")
        if action != "save":
            stray = sorted(_given(title=title, template=template, variables=variables, all_subscribed=all_subscribed,
                                  include_tags=include_tags, exclude_tags=exclude_tags, not_opened=not_opened,
                                  scheduled_at=scheduled_at, utm_campaign=utm_campaign))
            if stray:
                raise ValueError(f"{action} takes no {', '.join(stray)}: only save changes a campaign. "
                                 "Save the draft, preview it again, then " + action + ".")
        if action in _CAMPAIGN_GETS:
            out = client.get_method(_CAMPAIGN_API + _CAMPAIGN_GETS[action], {"campaign": campaign})
            if action == "preview" and isinstance(out, dict) and "confirm" in out:
                # The POS names the code `confirm`; here that name is the confirm=true gate.
                out = {("code" if key == "confirm" else key): value for key, value in out.items()}
            return out
        if action in ("send", "schedule"):
            if not (code or "").strip():
                raise ValueError(f"{action} needs code: the confirmation code from marketing_campaign preview. "
                                 "Preview, show the user the result, then use that code.")
        elif code:
            raise ValueError(f"{action} takes no code.")
        require_confirm(f"marketing_campaign {action} {campaign or title}", confirm)
        if action == "save":
            return client.call_method(_CAMPAIGN_API + "campaign_save", _given(
                campaign=campaign, title=title, template=template, variables=variables, all_subscribed=all_subscribed,
                include_tags=None if include_tags is None else _tags(include_tags),
                exclude_tags=None if exclude_tags is None else _tags(exclude_tags),
                not_opened=not_opened, scheduled_at=scheduled_at, utm_campaign=utm_campaign))
        if action in ("send", "schedule"):
            return client.call_method(_CAMPAIGN_API + f"campaign_{action}",
                                      {"campaign": campaign, "confirm": code.strip()})
        return client.call_method(_CAMPAIGN_API + _CAMPAIGN_POSTS[action], {"campaign": campaign})

    @mcp.tool()
    def marketing_arrivals(action: Literal["list", "recipients", "create"] = "list",
                           query: str | None = None, page: int | None = None,
                           product_ids: list[int] | None = None, coupon: str | None = None,
                           title: str | None = None, subject: str | None = None, headline: str | None = None,
                           dropship: bool = False, confirm: bool = False) -> Any:
        """Featured products (the POS page, formerly New arrivals): the website's products an email can feature,
        and the draft campaign made from them. Nothing here sends email: a draft is previewed and sent with
        marketing_campaign.

        list: one page (24) of the products the website could show in the email (published, not sold out, not
        drop-ship unless dropship=true), newest first; query searches name or SKU, page goes on (more: true
        when there is a next).
        Each is {id, name, price_label, image, url, models, featured_at, featured_in, no_coupon}: price_label is
        what the website shows (its MAP text when the price is hidden), featured_at / featured_in when and by
        which campaign it was last featured (null: never). Also mode (Off, Dry run or Live), answered /
        website_error, coupon / coupon_error when a coupon is named, and cannot_send. Empty while the Featured
        products email is Off (Marketing Settings, Automatic emails). Read-only.
        recipients: who an email of product_ids (ids seen in list) would reach now: the new-arrivals list, plus
        the people watching a model among the products, who get a version with their model first; defaults:
        {title, subject, headline} that create uses for each left out. Read-only.
        create: make a draft campaign featuring product_ids (1 to 8 ids from list; a product may be featured
        again; pass dropship=true when any is a drop-ship listing), with coupon (a coupon code of the website) when given; title (the campaign's name), subject
        (the mail's subject) and headline (the big line at the top of the mail) each default when left out. The
        model alert version keeps its own subject. Returns {campaign, status, mode}. Then marketing_campaign
        preview and send: it is sent now, never scheduled, and the send is refused if a product was sold or
        changed on the website since. In Dry run the draft cannot be sent. Requires confirm=true."""
        client = get_client()
        if action == "list":
            return client.get_method(_ARRIVALS_API + "overview", _given(query=query or None, page=page, coupon=coupon,
                                                                       dropship=1 if dropship else None))
        if action == "recipients":
            return client.get_method(_ARRIVALS_API + "recipients", _given(product_ids=product_ids or None))
        if action != "create":
            raise ValueError(f"unknown action {action}: list, recipients or create.")
        if not product_ids:
            raise ValueError("create needs product_ids: 1 to 8 ids from marketing_arrivals list.")
        require_confirm(f"marketing_arrivals {action}", confirm)
        return client.call_method(_ARRIVALS_API + "create_campaign", _given(product_ids=product_ids, coupon=coupon,
                                                                                  title=title, subject=subject,
                                                                                  headline=headline,
                                                                                  dropship=1 if dropship else None))

    @mcp.tool()
    def marketing_import(contacts: list[dict[str, Any] | str], tags: list[str] | None = None,
                         consent_channel: str | None = None, source: str | None = None, dry_run: bool = True,
                         confirm: bool = False) -> Any:
        """Add a batch of contacts to the marketing list. A dry run by default: reports what would happen and
        writes nothing; dry_run=false with confirm=true writes. Sends nothing.


        contacts: [{email, first_name, last_name}] or plain addresses, at most 5000. A new address becomes a Not
        Subscribed contact; blank names are filled, never overwritten; every contact gets tags (lowercase
        letters, digits, dashes). With consent_channel (where they agreed, e.g. "sign-up sheet") a Not
        Subscribed contact becomes Subscribed: give it only for people who really agreed to marketing email.
        Without it nobody's status changes. A contact that unsubscribed, bounced or complained is never
        touched. source says where the list came from. Needs a manager.
        Returns the counts (rows, created, existing, subscribed, kept_suppressed, invalid, duplicates, tagged
        per tag, ...); a dry run reports the same numbers the real run then gives. Run the dry run first and
        show the user."""
        if not contacts:
            raise ValueError("Give at least one contact.")
        if not dry_run:
            require_confirm("marketing_import", confirm)
        return get_client().call_method(_API + "import_contacts", _given(
            contacts=contacts, tags=None if tags is None else _tags(tags), consent_channel=consent_channel,
            source=source, dry_run=1 if dry_run else 0), timeout=_IMPORT_TIMEOUT)

    @mcp.tool()
    def marketing_overview(campaigns: int = 5) -> Any:
        """The marketing list at a glance: contacts per status, each tag with its contacts and subscribed
        count (largest first), the latest campaigns with their numbers, and cannot_send (why a campaign would
        not be sent right now, null if it would). Read-only. campaigns is how many latest campaigns (at most
        200)."""
        return get_client().get_method(_API + "overview", {"campaigns": min(max(campaigns, 1), 200)})


_SETTINGS = "Marketing Settings"
_CUSTOM = "Marketing Custom Email"
# What marketing_settings save may change. The SNS confirmation is the site's own record of a verified
# message, and the automatic emails' modes go through marketing_automation set_mode.
_SETTINGS_WRITABLE = frozenset({"enabled", "auto_subscribe_customers", "review_url", "email_account", "reply_to",
                                "track_opens", "track_clicks", "email_accent", "email_logo", "sns_topic_arn"})
_CUSTOM_WRITABLE = frozenset({"label", "trigger", "delay_days", "item_groups", "template", "include_tags",
                              "exclude_tags"})


def _only(values: dict | None, allowed: frozenset, what: str) -> dict:
    values = dict(values or {})
    if not values:
        raise ValueError(f"Give the {what} fields to change.")
    bad = sorted(set(values) - allowed)
    if bad:
        raise ValueError(f"Not changed here: {', '.join(bad)}. {what.capitalize()} fields: {', '.join(sorted(allowed))}.")
    return values


def register_admin(mcp: Any) -> None:
    @mcp.tool()
    def marketing_contacts_bulk(action: Literal["tag", "unsubscribe"], contacts: list[str],
                                add: list[str] | None = None, remove: list[str] | None = None,
                                reason: str | None = None, confirm: bool = False) -> Any:
        """Several marketing contacts at once (their emails, at most 500), all or nothing: a contact that is
        not on file refuses the whole call.
        tag: add and remove tags (lowercase letters, digits, dashes). Returns how many contacts each tag was
        new to / was taken off.
        unsubscribe: stop marketing mail to them (reason optional, goes on each log); one already
        suppressed is left as it is. Returns {unsubscribed, unchanged}.
        Sends nothing. Requires confirm=true."""
        names = [c.strip() for c in contacts or [] if c and c.strip()]
        if not names:
            raise ValueError("Name at least one contact.")
        if len(names) > 500:
            raise ValueError("At most 500 contacts at once.")
        if action == "tag":
            add, remove = _tags(add), _tags(remove)
            if reason or not (add or remove):
                raise ValueError("tag takes add and/or remove, and no reason.")
            if set(add) & set(remove):
                raise ValueError("A tag cannot be added and removed at once.")
        elif add or remove:
            raise ValueError("unsubscribe takes no tags.")
        require_confirm(f"marketing_contacts_bulk {action} on {len(names)} contacts", confirm)
        if action == "tag":
            return get_client().call_method(_API + "tag_contacts", {"contacts": names, "add": add, "remove": remove})
        return get_client().call_method(_API + "unsubscribe_contacts", _given(contacts=names, reason=reason))

    @mcp.tool()
    def marketing_tag_manage(tag: str, to: str | None = None, confirm: bool = False) -> Any:
        """Rename a tag, merge it into another, or delete it, on every marketing contact at once (a manager).
        Returns {tag, to, contacts, campaigns, custom_emails}. Sends nothing. Requires confirm=true.

        With to: every contact tagged tag gets to instead (a merge when some have to already); draft
        campaigns and custom automatic emails that name tag are changed to name to. Without to: tag comes off
        every contact. Refused, with nothing changed: while a scheduled, sending or paused campaign names
        tag; a merge that would leave a campaign or custom email including and excluding to; a delete while
        a draft campaign or custom email names tag. The tags the POS reads by name (new-arrivals,
        back-in-stock, in-store, welcomed) cannot be renamed or deleted; another tag can be merged into one,
        except welcomed."""
        if to is not None and not to.strip():
            raise ValueError("to is the new name: leave it out to delete the tag.")
        tag, to = (tag or "").strip(), to.strip() if to else None
        if not tag:
            raise ValueError("Name the tag.")
        if tag == to:
            raise ValueError("to must be another name.")
        require_confirm(f"marketing_tag_manage {tag} -> {to or '(delete)'}", confirm)
        return get_client().call_method(_API + "manage_tag", _given(tag=tag, to=to))

    @mcp.tool()
    def marketing_settings(action: Literal["get", "save", "test_email"] = "get", values: dict | None = None,
                           confirm: bool = False) -> Any:
        """Marketing Settings: the switch, the sending account, tracking, the email design and the bounce feed.

        get (read-only): the settings, plus connected (bounces and complaints reach the site), verified_at,
        sender, and the automatic emails with their mode and last-7-days counts.
        save: change some of enabled, auto_subscribe_customers, review_url, email_account (an Email Account),
        reply_to, track_opens, track_clicks, email_accent (a #hex colour), email_logo (an image URL),
        sns_topic_arn. enabled=0 stops every marketing mail at once. Automatic email modes: use
        marketing_automation set_mode. A System Manager's. Requires confirm=true.
        test_email: queue a test marketing email to the signed-in user's own address, the way every marketing
        mail goes. Requires confirm=true."""
        client = get_client()
        if action == "get":
            if values:
                raise ValueError("get takes no values.")
            settings = client.get_document(_SETTINGS, _SETTINGS)
            state = client.get_method("ffl_core.api.marketing_automations.overview", {})
            return {"settings": settings, **(state or {})}
        if action == "test_email":
            if values:
                raise ValueError("test_email takes no values.")
            require_confirm("marketing_settings test_email", confirm)
            return client.call_method("ffl_core.api.marketing_mail.send_test_email", {})
        clean = _only(values, _SETTINGS_WRITABLE, "settings")
        check_fields_writable(_SETTINGS, clean)
        require_confirm(f"marketing_settings save {', '.join(sorted(clean))}", confirm)
        return client.update_document(_SETTINGS, _SETTINGS, clean)

    @mcp.tool()
    def marketing_automation(action: Literal["list", "set_mode", "get", "save", "delete"] = "list",
                             key: str | None = None, mode: Literal["Off", "Dry run", "Live"] | None = None,
                             values: dict | None = None, confirm: bool = False) -> Any:
        """The automatic emails: the built-in ones (welcome, new arrivals, reviews, ...) and the custom ones
        staff add, each Off, Dry run (logs who it would send to, sends nothing) or Live (emails customers).

        list (read-only): every automatic email {key, label, template, mode, custom, sent, would_send} with
        the last 7 days' counts.
        set_mode: switch automatic email *key* (from list) to mode; the POS changes that row alone and refuses a
        key it does not know. Live emails real customers from then on; run Dry run first and show the user its
        would_send count. Requires confirm=true.
        get (read-only): custom email *key* in full.
        save: create a custom email (no key) or change custom email *key*. values: label (its name; the key
        is made from it), trigger ("Joined the list", "Web order completed" or "Store purchase"), delay_days
        (0 or more), item_groups ([{"item_group": ...}], for the purchase triggers), template (a Marketing
        Template), include_tags, exclude_tags (comma-separated). A new one starts Off. Requires confirm=true.
        delete: delete custom email *key*; its mode row goes with it. Requires confirm=true.
        Settings and custom emails are a System Manager's."""
        client = get_client()
        if action == "list":
            if key or mode or values:
                raise ValueError("list takes no key, mode or values.")
            return (client.get_method("ffl_core.api.marketing_automations.overview", {}) or {}).get("automations", [])
        if action == "save" and not key:
            clean = _only(values, _CUSTOM_WRITABLE, "custom email")
            if mode:
                raise ValueError("A new custom email starts Off: save it, then set_mode.")
            check_fields_writable(_CUSTOM, clean)
            require_confirm(f"marketing_automation create {clean.get('label')!r}", confirm)
            return client.create_document(_CUSTOM, clean)
        if not key:
            raise ValueError(f"{action} needs key.")
        if action == "get":
            if mode or values:
                raise ValueError("get takes key only.")
            return client.get_document(_CUSTOM, key)
        if action == "set_mode":
            if not mode or values:
                raise ValueError("set_mode takes key and mode only.")
            require_confirm(f"marketing_automation set_mode {key} -> {mode}", confirm)
            return client.call_method("ffl_core.api.marketing_automations.set_mode", {"key": key, "mode": mode})
        if mode:
            raise ValueError(f"{action} takes no mode: use set_mode.")
        if action == "save":
            clean = _only(values, _CUSTOM_WRITABLE, "custom email")
            check_fields_writable(_CUSTOM, clean)
            require_confirm(f"marketing_automation save {key}", confirm)
            return client.update_document(_CUSTOM, key, clean)
        if values:
            raise ValueError("delete takes no values.")
        require_confirm(f"marketing_automation delete {key}", confirm)
        return client.delete_document(_CUSTOM, key)
