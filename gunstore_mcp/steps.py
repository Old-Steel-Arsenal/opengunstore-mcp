"""run_steps: several writes the user confirms once, as one list.

The list the user sees is built here from the arguments that will be sent, never from
the caller's own words. Each step is first run in listing mode: its tool goes as far as
its confirmation point and stops there (safety.stop_if_listing), and the POS client
refuses anything but a GET meanwhile (frappe_client._request), so building the list
cannot write. After the yes the steps run in order and stop at the first failure.

What may be in a list is an allowlist (owner's decision): documents to submit, a gun's
model, receiving, dispositions, website listings. Everything else is confirmed on its own,
notably card charges and refunds, delete and cancel, mail to customers, the 4473
manager override, serial and cost corrections, and extensions. A new tool starts there.
"""
from __future__ import annotations

import inspect
import json
import re
import time
from typing import Any

from pydantic import validate_call

from . import audit, safety
from .frappe_client import get_client
from .modes import listing
from .summaries import TOOLS

LISTABLE = frozenset({
    # drafts: no confirmation of their own; here so that a later step can submit them
    "frappe_create_document", "frappe_update_document",
    "frappe_submit_document", "record_payment", "gb_record_payment",
    "frappe_run_method",  # LISTABLE_METHODS only
    "receive_goods", "distributor_receive",
    "dispose_order", "dispose_web_order", "gb_dispose_order",
    "woo_push_item", "woo_delist_item", "woo_push_serial", "woo_delist_serial",
})
LISTABLE_METHODS = frozenset({
    "ffl_integrations.fastbound.importer.reassign_serial_to_item",
    "ffl_core.api.receive_goods.create_item",
})
MAX_STEPS = 30
# lazy: no new step starts after this many seconds, so the answer gets back before the
# client gives up on the call; a background job with a status tool if lists outgrow it.
TIME_BUDGET = 100
# The user must be able to read all of it: a longer list is refused, never cut.
TEXT_MAX = 12000
# One text argument on the form of a call on its own (an email body, a note).
VALUE_MAX = 500

# The connector surface each step is audited under; None on the local server, which
# keeps no audit trail. Set by server.register_tools.
AUDIT_SURFACE: str | None = None

_REF = re.compile(r"\{\{\s*(\d+)\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\}\}")


class StepsStopped(RuntimeError):
    """A step failed or time ran out: what is done, what is not."""


# ---------------------------------------------------------------- the list

def _short(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)


def _text(values: dict, secret: str = "(credential, not sent)") -> str:
    """Everything in `values`, nothing left out: an emptied field is a change too. A
    credential is named as not sent, because strip_passwords drops it."""
    out = []
    if values.get("item_code") and "qty" in values:
        values = dict(values)
        out.append(f"{values.pop('qty')} x {values.pop('item_code')}")
    for key, value in values.items():
        if safety._CREDENTIAL_NAME.search(str(key)):
            text = secret
        elif value in (None, "", [], {}):
            text = "(empty)"
        elif isinstance(value, dict):
            text = f"({_text(value, secret)})"
        elif isinstance(value, list):
            text = "; ".join(f"[{_text(v, secret)}]" if isinstance(v, dict) else _short(v) for v in value)
        else:
            text = _short(value)
        out.append(f"{key}: {text}")
    return ", ".join(out)


# A saved record has a hundred fields; these say what it is about.
_SAVED = ("is_return", "return_against", "payment_type", "paid_from", "paid_to", "reference_no", "customer", "customer_name", "supplier", "party", "source_name", "source_ffl", "purpose",
          "disposition_type", "item", "serial", "serial_no", "cost", "destination_ffl",
          "ffl_destination_ffl", "ffl_license", "ffl_business_name", "ffl_number", "mode_of_payment",
          "grand_total", "order_total", "paid_amount", "total_debit", "outstanding_amount")
_SAVED_TABLES = ("items", "lines", "serials", "accounts", "references")
_SAVED_ROW = ("item_code", "qty", "title", "serial_no", "serial_number", "serial", "confirmed_serial", "rate", "basic_rate",
              "valuation_rate", "s_warehouse", "t_warehouse", "account", "party",
              "debit_in_account_currency", "credit_in_account_currency", "reference_name",
              "allocated_amount")
# Fields where 0 is news (a gun at $0), not just an unused default.
_ZERO_SHOWN = frozenset({"qty", "rate", "basic_rate", "valuation_rate", "cost", "grand_total"})
# tool -> the record it acts on, read so the form shows its guns, licence and amounts.
_RECORD = {"record_payment": "Sales Invoice", "dispose_order": "Sales Invoice",
           "dispose_web_order": "Woo Online Order",
           "gb_dispose_order": "GunBroker Order", "gb_record_payment": "GunBroker Order"}


# (tool, its action) where a blank amount takes the whole balance.
_BLANK_IS_ALL = {("record_payment", None), ("charge_saved_card", None), ("send_payment_link", None),
                 ("card_terminal_charge", "start"), ("pos_ticket", "tender"), ("pos_ticket", "start_card")}


def _takes_all(tool: str, args: dict) -> bool:
    return (tool, args.get("action")) in _BLANK_IS_ALL and args.get("amount") is None


def _refuse_override(values: dict) -> None:
    if values.get("manual_override") not in (None, "", 0, "0"):
        raise safety.WriteRefused("a 4473 override is confirmed on its own: call it outside the list.")


def _saved(doctype: str, name: str) -> str:
    def pick(row: dict, keys: tuple) -> dict:
        return {k: row[k] for k in keys
                if row.get(k) or (k in _ZERO_SHOWN and row.get(k) is not None)}

    doc = get_client().get_document(doctype, name) or {}
    _refuse_override(doc)
    shown = pick(doc, _SAVED)
    for table in _SAVED_TABLES:
        rows = [pick(row, _SAVED_ROW) for row in doc.get(table) or []]
        if any(rows):
            shown[table] = [r for r in rows if r]
    return _text(shown)


def _details(tool: str, args: dict, touched: dict[tuple, int], n: int) -> str:
    """What the action's own text does not say. `touched`: record -> the last step of this
    list that acts on it; what is saved now is then only the state before that step."""
    if tool in ("frappe_create_document", "frappe_update_document"):
        _refuse_override(args["values"])
        if tool == "frappe_update_document":
            touched[(args["doctype"], args["name"])] = n
        return _text(args["values"])
    if tool == "frappe_run_method":
        return _text(args.get("kwargs") or {})
    if tool == "frappe_submit_document":
        record, given = (args["doctype"], args["name"]), {}
    else:
        first = next(iter(inspect.signature(TOOLS[tool]).parameters))
        # The first argument is the record the action names; a payload is not.
        given = {k: v for k, v in args.items() if k != first or not isinstance(v, str)}
        record = (_RECORD.get(tool), args.get(first))
        if _takes_all(tool, args):
            given["amount"] = "all that is outstanding"
    parts = [_text(given)] if given else []
    if record[0] and not _REF.search(record[1]):
        saved = _saved(*record)
        if record in touched:
            saved = f"before step {touched[record]} changes it: {saved}"
        parts.append(saved)
        touched[record] = n
    return "; ".join(p for p in parts if p)


def _cut(value: Any) -> Any:
    """`value` with JSON text read and every long text shortened, so no argument hides another."""
    if isinstance(value, dict):
        return {k: _cut(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_cut(v) for v in value]
    if not isinstance(value, str):
        return value
    if value[:1] in ("{", "["):
        try:
            return _cut(json.loads(value))
        except ValueError:
            pass
    return value if len(value) <= VALUE_MAX else _cut_at(value, VALUE_MAX)


def _cut_at(text: str, size: int) -> str:
    return f"{text[:size]}... (cut, {len(text)} characters in all)"


def call_details(tool: str, args: dict, action: str) -> str:
    """For the form of a call on its own: the arguments its action does not name, one a line,
    so no value can pass for another argument. Arguments the tool does not have are left out:
    they change nothing."""
    known = inspect.signature(TOOLS[tool]).parameters if tool in TOOLS else args

    def named(value: Any) -> bool:  # never a number: "SI-1 5" does not say what the 5 is
        return isinstance(value, str) and re.search(r"[^\d.,\s]", value) is not None \
            and re.search(rf"(?<!\S){re.escape(value)}(?!\S)", action) is not None

    given = {k: _cut(v) for k, v in args.items()
             if k in known and k != "confirm" and v is not None and not named(v)}
    if _takes_all(tool, args):
        given["amount"] = "all that is outstanding"
    rows = sorted(given.items(), key=lambda kv: isinstance(kv[1], (dict, list)))
    text = "\n".join(" ".join(_text({k: v}, secret="(hidden)").split()) for k, v in rows)
    return text if len(text) <= TEXT_MAX else _cut_at(text, TEXT_MAX)


def _checked(tool: str, args: dict) -> str:
    """The action the tool would ask the user to confirm; raises when it may not be in a
    list or refuses its arguments. Writes nothing."""
    if tool not in LISTABLE or tool not in TOOLS:
        raise safety.WriteRefused(f"{tool} cannot be in a list: call it on its own. "
                                  f"Allowed: {', '.join(sorted(LISTABLE & set(TOOLS)))}.")
    if tool == "frappe_run_method" and args.get("method") not in LISTABLE_METHODS:
        raise safety.WriteRefused(f"method {args.get('method')} cannot be in a list: call it on "
                                  f"its own. Allowed: {', '.join(sorted(LISTABLE_METHODS))}.")
    token = listing.set(True)
    try:
        validate_call(TOOLS[tool])(**args)
    except safety.ConfirmationNeeded as stop:
        return stop.action
    finally:
        listing.reset(token)
    raise safety.WriteRefused(f"{tool} with these arguments writes nothing to confirm: "
                              "call it on its own.")


def _parse(steps: list[dict]) -> list[tuple[str, dict]]:
    if not steps or len(steps) > MAX_STEPS:
        raise ValueError(f"steps takes 1 to {MAX_STEPS} steps (got {len(steps or [])}).")
    out = []
    for n, step in enumerate(steps, 1):
        if not isinstance(step.get("tool"), str) or not isinstance(step.get("arguments", {}), dict) \
                or set(step) - {"tool", "arguments"}:
            raise ValueError(f"step {n} must be {{tool, arguments}}.")
        args = {k: v for k, v in step.get("arguments", {}).items() if k != "confirm"}
        written = json.dumps(args, default=str)
        if "{{" in _REF.sub("", written):
            raise ValueError(f"step {n}: an earlier step's result is written {{{{1.name}}}}, "
                             "the step number and a field of its answer.")
        for ref in _REF.finditer(written):
            if not 1 <= int(ref.group(1)) < n:
                raise ValueError(f"step {n}: {ref.group(0)} must name an earlier step.")
        out.append((step["tool"], args))
    return out


class Plan:
    """The parsed steps, with the text the user confirms."""

    def __init__(self, steps: list[dict]) -> None:
        self.steps = _parse(steps)
        self.actions: list[str] = []
        lines = []
        touched: dict[tuple, int] = {}
        for n, (tool, args) in enumerate(self.steps, 1):
            try:
                action = _checked(tool, args)
                details = _details(tool, args, touched, n)
            except Exception as exc:
                raise safety.WriteRefused(f"Nothing was done. Step {n} ({tool}): {exc}") from exc
            self.actions.append(action)
            line = " ".join((f"{action} ({details})" if details else action).split())
            line = _REF.sub(lambda m: f"<{m.group(2)} from step {m.group(1)}>", line)
            lines.append(f"{n}. {line}")
        self.text = (f"{len(lines)} step(s), in this order, stopping at the first error:\n"
                     + "\n".join(lines))
        if len(self.text) > TEXT_MAX:
            raise safety.WriteRefused("Nothing was done. The list is too long for the user to read "
                                      "in one form: send it as shorter lists.")

    # ------------------------------------------------------------ running it

    def run(self) -> dict:
        started = time.monotonic()
        results: list[Any] = []
        for n, (tool, template) in enumerate(self.steps, 1):
            if n > 1 and time.monotonic() - started > TIME_BUDGET:
                raise self._stopped(results, n, "not started: the list has run for "
                                    f"{TIME_BUDGET} seconds. Send the rest as a new list.", ran=False)
            try:
                args = _resolve(template, results)
                # A filled-in reference is checked again, as the call it now is.
                action = self.actions[n - 1] if args == template else _checked(tool, args)
                result = self._call(tool, args, action)
                if _failed(result):
                    raise RuntimeError(f"the POS answered {_short(result)[:500]}")
                if tool == "frappe_submit_document" and isinstance(result, dict) \
                        and result.get("docstatus") == 0:
                    raise RuntimeError("it is still a draft: the POS submits a large document in "
                                       "the background. Wait until it is submitted")
                # stripped_note wraps the document when a credential field was dropped.
                if isinstance(result, dict) and "stripped_password_fields" in result:
                    result = result["result"]
                results.append(result)
            except Exception as exc:
                raise self._stopped(results, n, f"{type(exc).__name__}: {exc}") from exc
        return {"ok": True, "steps": [{"step": n, "tool": t, "result": _brief(r)}
                                      for n, ((t, _), r) in enumerate(zip(self.steps, results), 1)]}

    @staticmethod
    def _call(tool: str, args: dict, action: str) -> Any:
        fn = validate_call(TOOLS[tool])
        if "confirm" in TOOLS[tool].__annotations__:
            args = {**args, "confirm": True}
        # Only this step's own action counts as confirmed while it runs.
        token = safety.user_confirmed.set(frozenset({action}))
        try:
            if AUDIT_SURFACE:
                return audit.audited(fn, tool, AUDIT_SURFACE, (), args)
            return fn(**args)
        finally:
            safety.user_confirmed.reset(token)

    def _stopped(self, results: list, n: int, why: str, ran: bool = True) -> StepsStopped:
        done = "; ".join(f"{i} {self.actions[i - 1]} -> {_short(_brief(r))[:200]}"
                         for i, r in enumerate(results, 1)) or "none"
        rest = ", ".join(str(i) for i in range(n + 1, len(self.steps) + 1)) or "none"
        note = (" Look at the record before repeating this step: a call that timed out may "
                "still have been booked.") if ran else ""
        return StepsStopped(f"Stopped at step {n} ({self.actions[n - 1]}): {why}{note}\n"
                            f"Done, do not repeat: {done}.\nNot started after it: {rest}.")


def _failed(result: Any) -> bool:
    """Some POS methods report a failure in their answer instead of raising. A saved
    document is no such answer: `error` can be one of its fields."""
    return isinstance(result, dict) and not (result.get("doctype") and result.get("name")) and (
        any(result.get(k) is False or result.get(k) == 0 for k in ("ok", "success"))
        or bool(result.get("error") or result.get("errors")))


def _resolve(value: Any, results: list) -> Any:
    if isinstance(value, dict):
        return {k: _resolve(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, results) for v in value]
    if not isinstance(value, str):
        return value

    def fill(m: re.Match) -> str:
        found: Any = results[int(m.group(1)) - 1]
        for part in m.group(2).split("."):
            found = found.get(part) if isinstance(found, dict) else None
        if not isinstance(found, (str, int, float)) or found == "":
            raise ValueError(f"step {m.group(1)} returned no {m.group(2)}")
        return str(found)

    return _REF.sub(fill, value)


def _brief(result: Any) -> Any:
    """A saved document comes back whole; its identity is enough here. "raw" is the
    whole WooCommerce product behind a push."""
    if isinstance(result, dict) and result.get("doctype") and result.get("name"):
        return {k: result[k] for k in ("doctype", "name", "docstatus", "status", "grand_total")
                if result.get(k) is not None}
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if k != "raw"}
    return result
