"""OpenGunstore admin MCP server.

Run: `gunstore-mcp` (console script) or `python -m gunstore_mcp.server`.

Transports (GUNSTORE_MCP_TRANSPORT): "stdio" (default) = the local server, one
API key from mcp/.env (see .env.example); "http" = the remote connector — an
OAuth resource server whose authorization server is the POS itself. It holds no
key: every request carries the signed-in user's bearer token, verified against
the POS (auth.FrappeTokenVerifier) and forwarded on every call.

Modes (GUNSTORE_MCP_MODE): "full" (default) = the whole surface; "cpa" = the
read-only accountant surface (exactly the tools in modes.CPA_TOOL_NAMES; the
write tools are never registered); "web" = the WordPress abilities bridge (web.py:
a site's abilities, read and, where the deployment lists them, write; no POS
tools; remote only).

GUNSTORE_MCP_DISTRIBUTOR_ACTIONS=1 additionally opts into the 4 distributor queue
actions, which are NOT registered otherwise. Sizes are asserted in tests rather
than restated here — this docstring is where the last stale count lived."""
from __future__ import annotations

import functools
import inspect
import json
import logging
import traceback
from urllib.parse import urlparse

import anyio

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult
from mcp.types.version import is_version_at_least
from mcp.server.transport_security import TransportSecuritySettings

from starlette.responses import JSONResponse
from starlette.routing import Route

from . import __version__, audit, safety, skills, steps, summaries
from .auth import FrappeTokenVerifier
from .frappe_client import FrappeAPIError
from .config import HTTP, get_config, get_transport, store_host
from .modes import (CPA_MODE, CPA_TOOL_NAMES, FULL_MODE, WEB_MODE, WEB_SURFACE, CpaModeRefused,
                    FilteredMCP, get_mode)
from .tools import (crm, compliance, curated, customers, distributor, generic, hr, marketing, orders,
                    range_board, reports, services, shopfloor)


logger = logging.getLogger(__name__)


# The one question a confirmation round asks, and the form it is asked with.
CONFIRM_KEY = "confirm"
# Not `required`, ticked by default: Claude does not treat a required boolean the same
# way on every surface, and an unticked box can come back false on Submit. The yes is
# the Submit (accept); only an explicit false (the box unticked) takes it back.
_CONFIRM_SCHEMA = {"type": "object",
                   "properties": {CONFIRM_KEY: {"type": "boolean", "title": "Confirm",
                                                "default": True}}}


def _can_ask(context) -> bool:
    """Can this call put a form in front of the user? Only on protocol 2026-07-28 or
    later, where the question rides the call's result: the remote connector is
    stateless, so an older session has no channel to ask on mid-call."""
    if context is None or not is_version_at_least(context.protocol_version or "", "2026-07-28"):
        return False
    caps = context.client_capabilities
    elicitation = caps.elicitation if caps is not None else None
    # An empty elicitation capability means form mode (the spec's default).
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _routine(exc: BaseException) -> bool:
    """A deliberate refusal (this server's guards, or the POS answering 4xx): no
    traceback in the log. Everything else, POS 5xx included, keeps one."""
    return (isinstance(exc, (safety.WriteRefused, CpaModeRefused))
            or (isinstance(exc, FrappeAPIError) and exc.status < 500))


def _field(obj, name: str):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _refusal(answer) -> str | None:
    """None when the user said yes; otherwise how they did not, for the caller."""
    action = _field(answer, "action")
    ticked = (_field(answer, "content") or {}).get(CONFIRM_KEY)
    logger.info("Confirmation answer: action=%r confirm=%r", action, ticked)
    if action == "accept":
        return None if ticked is not False else "the Confirm box was unticked"
    if action == "decline":
        return "the user declined"
    if action == "cancel":
        return "the request was closed or timed out before an answer"
    return "no answer came back"


class GunstoreMCP(MCPServer):
    """MCPServer that tells the caller why a tool failed, and asks the user to
    confirm consequential writes itself where the client can show a form.

    The SDK reports any exception other than ToolError as a bare "Error executing
    tool <name>". Every message this server raises is written for the caller to
    act on — the POS's own refusal, a confirm/reason rule, an audit record that
    could not be written — so the reason is kept, as the v1 SDK kept it.

    Confirmation (safety.require_confirm): with a client that can ask, a tool that
    reaches require_confirm ends the round with the question instead of a result;
    the client shows it to the user and calls again with the answer, and the tool
    runs from the top with that action confirmed. The round state (the actions
    confirmed so far) is sealed by the SDK and bound to this tool, these arguments
    and this user, for 10 minutes."""

    # streamable_http_app() kwargs for the remote connector, set by build().
    app_kwargs: dict | None = None

    async def call_tool(self, name, arguments, context=None):
        asking = _can_ask(context)
        confirmed: list[str] = []
        if asking and context.request_state:
            try:
                state = json.loads(context.request_state)
            except ValueError:
                state = None
            if not (isinstance(state, dict) and state.get("tool") == name
                    and isinstance(state.get("actions"), list) and state["actions"]):
                raise ToolError(f"Error executing tool {name}: the confirmation state is not "
                                "valid. Call the tool again.")
            confirmed = [str(a) for a in state["actions"]]
            refusal = _refusal((context.input_responses or {}).get(CONFIRM_KEY))
            if refusal:
                raise ToolError(f"Error executing tool {name}: not done — the user did not "
                                f"confirm '{confirmed[-1]}' ({refusal}).")
        tokens = (safety.asking_user.set(asking), safety.user_confirmed.set(frozenset(confirmed)))
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            cause = exc.__cause__ or exc
            if isinstance(cause, safety.ConfirmationNeeded):
                return self._ask(name, [*confirmed, cause.action], arguments or {})
            # The type and stack only, never the message: it can name customers,
            # serials and amounts.
            stack = "" if _routine(cause) else "\n" + "".join(traceback.format_tb(cause.__traceback__))
            logger.warning("Tool %r failed: %s%s", name, type(cause).__name__, stack)
            raise ToolError(f"Error executing tool {name}: {cause}") from cause
        finally:
            safety.user_confirmed.reset(tokens[1])
            safety.asking_user.reset(tokens[0])

    @staticmethod
    def _ask(name: str, actions: list[str], arguments: dict) -> InputRequiredResult:
        action, details = actions[-1], ""
        if name != "run_steps":  # its action is the whole list already
            # Shown here only: the action itself is the round's key and goes to the audit log.
            details = steps.call_details(name, arguments, action)
            action = " ".join(action.split())
        store = store_host()
        message = f"Confirm on {store}: {action}" if store else f"Confirm: {action}"
        if details:
            message += f"\n{details}"
        return InputRequiredResult(
            input_requests={CONFIRM_KEY: ElicitRequest(params=ElicitRequestFormParams(
                message=message, requested_schema=_CONFIRM_SCHEMA))},
            request_state=json.dumps({"tool": name, "actions": actions}))


class ThreadedMCP:
    """Remote registration wrapper: every sync tool runs in a worker thread,
    inside an audit record.

    The tools block on requests; MCPServer calls a sync tool on the event loop, so
    one slow report would stall every other user of the process. anyio copies the
    request's contextvars into the worker, so get_access_token() still sees this
    request's token there — for the tool's own POS calls and for the audit trail."""

    def __init__(self, mcp, surface: str = FULL_MODE) -> None:
        self._mcp = mcp
        self._surface = surface

    def tool(self, *args, **kwargs):
        real = self._mcp.tool(*args, **kwargs)

        def deco(fn):
            if inspect.iscoroutinefunction(fn):
                # Would skip the audit record; wrap it here before allowing one.
                raise RuntimeError(f"async tool {fn.__name__} has no audited remote path.")

            @functools.wraps(fn)
            async def threaded(*a, **kw):
                return await anyio.to_thread.run_sync(functools.partial(
                    audit.audited, fn, fn.__name__, self._surface, a, kw))

            # MCPServer builds the schema from the signature and resolves string
            # annotations against the function's globals; hand it the resolved
            # signature so the wrapper's (server.py) globals never matter.
            threaded.__signature__ = inspect.signature(fn, eval_str=True)
            real(threaded)
            return fn

        return deco


def register_tools(mcp, mode: str | None = None) -> None:
    """Register the tool surface for `mode` (default: env GUNSTORE_MCP_MODE).

    cpa mode routes every registration through FilteredMCP so only the
    allowlisted tools ever reach tools/list."""
    mode = mode or get_mode()
    if mode not in (FULL_MODE, CPA_MODE):
        raise RuntimeError(f"Unknown server mode {mode!r}.")
    summaries.FULL_DOCS.clear()
    summaries.TOOLS.clear()
    steps.AUDIT_SURFACE = mode if isinstance(mcp, ThreadedMCP) else None
    base = summaries.SummarizedMCP(mcp)
    target = base if mode == FULL_MODE else FilteredMCP(base, CPA_TOOL_NAMES)
    generic.register(target)
    curated.register(target)
    distributor.register(target)
    reports.register(target)
    shopfloor.register(target)
    range_board.register(target)
    orders.register(target)
    customers.register(target)
    services.register(target)
    crm.register(target)
    marketing.register(target)
    compliance.register(target)
    hr.register(target)


def _http_settings() -> tuple[dict, dict]:
    """The remote connector's (MCPServer kwargs, streamable_http_app kwargs).

    The POS host's proxy maps https://pos.<domain>/connector/<mode>/mcp to this
    process's /mcp and forwards /.well-known/oauth-protected-resource/connector/
    <mode>/mcp unchanged (the metadata route follows the public URL, RFC 9728)."""
    cfg = get_config()
    if distributor.actions_enabled():
        # A developer .env can carry this; the remote surface never opens it.
        raise RuntimeError("The distributor action gate stays off on the remote connector — "
            "unset GUNSTORE_MCP_DISTRIBUTOR_ACTIONS.")
    if curated.gunbroker_actions_enabled() and get_mode() != FULL_MODE:
        raise RuntimeError("GUNSTORE_MCP_GUNBROKER_ACTIONS opens only the full connector.")
    # The GunBroker writes may open on the full connector: the POS deploy sets the
    # gate from that store's own GunBroker switch, because a store that can list a
    # gun must be able to end the listing (an end GunBroker does not confirm).
    public = urlparse(cfg.public_url)
    server_kwargs = {
        "token_verifier": FrappeTokenVerifier(cfg.backend_url, cfg.backend_host, cfg.timeout,
                                              surface=SURFACE[get_mode()]),
        # POS tokens carry no resource audience; FrappeTokenVerifier checks them with the POS.
        "auth": AuthSettings(issuer_url=cfg.base_url, resource_server_url=cfg.public_url,
                             validate_token_resource=False),
    }
    app_kwargs = {
        "host": cfg.host,
        "streamable_http_path": "/mcp",
        # Stateless: every request runs the server in ITS OWN context, so tools see
        # that request's token (a refreshed one included), nothing is kept between
        # requests, and a session id is not a credential anybody could replay.
        "stateless_http": True,
        # Bound to loopback, the SDK would otherwise allow only localhost Host
        # headers and refuse every request the proxy forwards.
        "transport_security": TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[public.netloc, "127.0.0.1:*", "localhost:*"],
            # Remote MCP clients connect server-to-server (no Origin); these cover
            # the browser-side ones (Claude, ChatGPT).
            allowed_origins=[f"{public.scheme}://{public.netloc}", "https://claude.ai",
                             "https://chatgpt.com", "https://chat.openai.com"],
        ),
    }
    return server_kwargs, app_kwargs


def _instructions(mode: str) -> str | None:
    """What the model is told about this server: which store it is. Clients show
    several stores' connectors side by side, all with the same tool names."""
    if mode == WEB_MODE:
        from .web import SITE_URL, writes_listed
        # WEB_SITE_URL is required in this mode (web.load_config refuses to start without it).
        if not writes_listed():
            return (f"This server reads ONE store's website: {store_host(SITE_URL)}. It is "
                    "read-only: it cannot change the site, and it has no POS tools. Every other "
                    "store has its own server with the same tool names. Before calling a tool "
                    "here, check the task is for this website; when reporting what you found, "
                    "name the site.")
        return (f"This server works on ONE store's website: {store_host(SITE_URL)}. It has no "
                "POS tools. Its read tools work for every user with website access; its write "
                "tools (each says \"Changes the website\") work only for a Website Connector "
                "Manager and change the live site. Before a write, tell the user exactly what "
                "will change and wait for a yes. Every other store has its own server with the "
                "same tool names. Before calling a tool here, check the task is for this "
                "website; when reporting what you found or changed, name the site.")
    help_line = ("Tool descriptions are summaries: before the first call of a tool whose "
                 "description ends in [more: tool_help], read its arguments and rules with "
                 "tool_help.")
    if mode == FULL_MODE:
        help_line += (" When the user has agreed to more than one write, send them together "
                      "with run_steps: they confirm the whole list once.")
    store = store_host()
    if not store:
        return help_line
    return (f"This server reads and writes ONE store's OpenGunstore POS: {store}. Every "
            "other store has its own server with the same tool names. Before calling a "
            "tool here, check the task is for this store; when reporting what was done, "
            "name the store. " + help_line)


# mode -> the POS connector surface it verifies tokens and audits calls under.
SURFACE = {FULL_MODE: FULL_MODE, CPA_MODE: CPA_MODE, WEB_MODE: WEB_SURFACE}
SERVER_NAMES = {FULL_MODE: "gunstore-pos", CPA_MODE: "gunstore-pos-cpa", WEB_MODE: "gunstore-web"}


def build() -> GunstoreMCP:
    mode = get_mode()
    remote = get_transport() == HTTP
    if mode == WEB_MODE and not remote:
        # It signs users in through the POS and audits there; a local server has neither.
        raise RuntimeError("GUNSTORE_MCP_MODE=web runs only as the remote connector "
                           "(GUNSTORE_MCP_TRANSPORT=http).")
    server_kwargs, app_kwargs = _http_settings() if remote else ({}, None)
    # The workflow skills walk through the full surface's writes: not offered on cpa or web.
    extensions = [skills.SkillsExtension()] if mode == FULL_MODE else []
    mcp = GunstoreMCP(SERVER_NAMES[mode], instructions=_instructions(mode), version=__version__,
                      extensions=extensions, **server_kwargs)
    mcp.app_kwargs = app_kwargs
    if extensions:
        skills.register(mcp)
    if mode == WEB_MODE:
        from . import web
        web.register(mcp)
    else:
        register_tools(ThreadedMCP(mcp, mode) if remote else mcp, mode)
        summaries.compact_schemas(mcp)
    return mcp


def http_app(server: GunstoreMCP):
    """The remote ASGI app, with the protected-resource metadata served by us.

    The SDK's own metadata writes the issuer through pydantic, which appends a
    "/" (https://pos.example.com/), while the POS reports its issuer without one;
    RFC 8414 §3.3 wants them identical and a strict client stops there. Our route
    is inserted first, so it answers instead."""
    cfg = get_config()
    if not server.app_kwargs:
        raise RuntimeError("http_app needs a server built for the http transport.")
    app = server.streamable_http_app(**server.app_kwargs)
    path = "/.well-known/oauth-protected-resource" + urlparse(cfg.public_url).path
    # scopes_supported: the one scope a dynamically registered POS client holds
    # ("all"); clients (ChatGPT included) request what is advertised here, and
    # the POS refuses any scope the client was not registered with.
    body = {"resource": cfg.public_url, "authorization_servers": [cfg.base_url],
            "scopes_supported": ["all"], "bearer_methods_supported": ["header"]}
    app.router.routes.insert(0, Route(path, lambda request: JSONResponse(body),
                                      methods=["GET"]))
    return app


mcp = build()


def main() -> None:
    if get_transport() != HTTP:
        mcp.run("stdio")
        return
    import uvicorn

    cfg = get_config()
    uvicorn.run(http_app(mcp), host=cfg.host, port=cfg.port, log_level="info")


if __name__ == "__main__":
    main()
