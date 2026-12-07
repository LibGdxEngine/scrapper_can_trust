"""The launch gate: no ad goes live without the human's approval.

Prompts ask the agents to keep campaigns as drafts, but a prompt is not a
lock and a published campaign spends real money. So the rule is also held in
code, in three parts that share one LaunchLedger:

- request_launch_approval, the lead's tool: checks the budget cap and that
  the verifier's latest check says MATCHES PLAN and is newer than the build
  log, then pauses the run and shows the human the numbers, the lead's and
  the ones the verifier read. Only the reply "approve" opens the gate, for
  that platform, for a few minutes.
- PublishGuard, a middleware on every agent with a browser. While the gate is
  closed for that agent's platform, every click, key press or selection must
  be a single action on an element id from a snapshot taken since the page
  last changed, so the guard knows the label of what is acted on; scripts may
  only open and read pages. A step whose label looks like publishing or
  switching ads on pauses the run and asks the human.
- BrowserTurns, a middleware on the lead: one browser task at a time, and an
  approval ends when the operator task it was given for returns.

The guard judges by labels, so a control with an unusual name can get past
it. The ad account's own spending limit is the last line of defence; tell
users to set one.
"""

import asyncio
import json
import math
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.errors import GraphBubbleUp
from langgraph.types import interrupt

from marketing.agents.ads.platforms import PLATFORMS

# At the client folder's top level, where no agent can write (they write only
# inside their output folders), so the record cannot be edited by a model.
RECORD_FILE = "ads-approvals.jsonl"
APPROVE_WORDS = {"approve", "approved"}
ALLOW_WORDS = {"allow", "allowed"}

# Labels that mean "this makes ads live", in English and Arabic. Arabic words
# match only as whole words (with or without "ال"): "نشر" is also inside
# "منشور" (a post).
_LETTER = f"[{chr(0x0600)}-{chr(0x06FF)}]"  # any Arabic letter
_ARABIC = rf"(?<!{_LETTER})(?:ال)?(?:نشر|إطلاق|اطلاق|تشغيل|تفعيل|إرسال|ارسال)(?!{_LETTER})"
PUBLISH_WORDS = re.compile(
    r"publish|launch|go\s*live|set\s*live|submit|place\s*order|(?<!de)activate|turn\s*on|"
    r"switch\s*on|resume|unpause|\benable|\bboost|\bpromote\b|\bstart\b(?!\s*(?:date|time))|"
    r"run\s*(?:ad|campaign)|" + _ARABIC,
    re.I)
# What a script may not do while the gate is closed: act on the page without
# an element id the guard can read a label for. (mouse.wheel only scrolls.)
ACTING_CALLS = re.compile(
    r"\.\s*(?:click|dblclick|tap|press|pressSequentially|type|check|uncheck|setChecked|"
    r"selectOption|submit|dispatchEvent|evaluate|evaluateHandle|sendClickEvent|dragTo|"
    r"dragAndDrop|focus)\s*\(|\b(?:keyboard|touchscreen)\s*\.|\bmouse\s*\.\s*(?!wheel)|"
    r"\$eval|addInitScript|addScriptTag|setContent",
    re.I)
# A status that means "running", where a status is picked from a list.
RUNNING_STATUS = re.compile(r"\bactive\b", re.I)
PICK_ROLES = {"option", "menuitem", "menuitemradio", "menuitemcheckbox", "radio"}
ACTING_OPS = {"click", "press", "select"}
SUBMIT_KEYS = {"enter", "return", "numpadenter", "space", " "}
# Snapshot lines look like "      [0-16] button: Publish".
SNAPSHOT_LINE = re.compile(r"^(\s*)\[([^\]\s]+)\]\s*(.*)$")
# A click on the text inside a button is a click on the button.
CLICKABLE_ROLES = {"button", "link", "menuitem", "menuitemcheckbox", "menuitemradio", "tab",
                   "switch", "checkbox", "radio", "option"}  # exact: "tab" is not "table"
# Fields one types into: their label ("Start date") says nothing about a click.
INPUT_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "slider"}
SEARCH_ROLES = {"searchbox", "combobox"}  # Enter here picks a suggestion

SCRIPT_RULE = (
    "Refused: while no launch is approved, a script may not click, press, type, select or "
    "run page code. Do those with `actions` on ids from a fresh snapshot, one click per "
    "call; scripts are for opening pages and reading them. If a control cannot be operated "
    "that way, use ask_human and ask the human to do that one step in the browser window.")
SNAPSHOT_RULE = (
    "Refused: take a snapshot first. A click, key press or selection must use an id from a "
    "snapshot taken after the last click or script, so that what you act on is known.")
PAGE_MOVED_RULE = (
    "Not run: the human allowed the step, but the page changed while the question was "
    "open. Take a snapshot and, if the step is still needed, do it again.")
ONE_CLICK_RULE = (
    "Refused: one click, key press or selection per call, and it must be the last action "
    "(fills may come before it). Take a snapshot after it, then go on.")
# A click returns before a single-page form has drawn its next step, so a
# snapshot taken at once can still show "Next" on the button that is about to
# say "Publish". A snapshot is therefore repeated until two in a row agree.
SETTLE_SECONDS = 0.7
SETTLE_TRIES = 3
SNAPSHOT_ID = re.compile(r"\[[^\]\s]+\]")
VERDICT_LINE = re.compile(r"^[\s>*-]*\**\s*Verdict\s*\**\s*:\s*\**\s*(.+?)\s*$", re.M | re.I)
MONEY_SECTION = re.compile(r"^##\s+Money and dates[^\n]*\n(.*?)(?=^##\s|\Z)", re.M | re.S | re.I)


def _word(reply) -> str:
    """The reply as one lowercase word, without quotes or a final full stop."""
    return str(reply).strip().strip("\"'`.!").lower()


def _role(text: str) -> str:
    """The role of a snapshot line's text: "button: Publish" -> "button"."""
    return re.split(r"[:,]", text, maxsplit=1)[0].strip().lower()


class LaunchLedger:
    """Which platforms the human has approved for launch, and until when.

    Approvals live in memory: a restarted process has none, so a crash can
    never leave a gate open. Every question and answer is also appended to
    <root>/ads-approvals.jsonl for the human's records.
    """

    def __init__(self, root, *, valid_minutes: float, clock=time.time):
        self.path = Path(root) / RECORD_FILE
        self.valid_minutes = valid_minutes
        self._clock = clock
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()
        # Counts the browser steps that can change the page, by any agent. A
        # guard's snapshot labels are good only for the version they were read at.
        self.page_version = 0

    def page_changed(self) -> None:
        with self._lock:
            self.page_version += 1

    def approve(self, platform: str) -> None:
        with self._lock:
            self._until[platform] = self._clock() + self.valid_minutes * 60

    def revoke(self, platform: str) -> None:
        with self._lock:
            self._until.pop(platform, None)

    def approved(self, platform: str | None) -> bool:
        with self._lock:
            return bool(platform) and self._clock() < self._until.get(platform, 0)

    def record(self, event: str, **fields) -> None:
        """Append one line to the record file; a write failure never stops the run."""
        line = {"at": datetime.now().isoformat(timespec="seconds"), "event": event, **fields}
        try:
            with self._lock, open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            pass


def make_request_launch_approval(root, ledger: LaunchLedger, *, output_folder: str = "ads",
                                 max_daily_budget: float = 0.0, budget_currency: str = ""):
    """Build the lead's request_launch_approval tool for the client folder `root`.

    max_daily_budget: 0 = no cap. budget_currency: the currency the cap is in;
    when set, a campaign in another currency is refused (500 EGP is not 500 USD).
    """
    ads = Path(root) / output_folder
    budget_currency = budget_currency.strip().upper()

    def verifier_read(platform: str) -> tuple[str, str]:
        """("", what the verifier read about money and dates) or (why not, "").

        The check file is written only by the campaign-verifier (agent.py
        gives no one else write access to /ads/checks/).
        """
        check, build = ads / "checks" / f"{platform}.md", ads / "build" / f"{platform}.md"
        where = f"/{output_folder}/checks/{platform}.md"
        if not check.is_file():
            return (f"REFUSED: {where} does not exist. The campaign-verifier must run "
                    "CHECK SETTINGS on the campaign first."), ""
        if build.is_file() and build.stat().st_mtime > check.stat().st_mtime:
            return (f"REFUSED: /{output_folder}/build/{platform}.md changed after the last "
                    "check. Run the campaign-verifier's CHECK SETTINGS again, then ask."), ""
        text = check.read_text(encoding="utf-8", errors="replace")
        verdicts = VERDICT_LINE.findall(text)
        verdict = verdicts[-1].upper() if verdicts else ""
        if "MATCHES PLAN" not in verdict or "DIFFERS" in verdict or "COULD NOT" in verdict:
            return (f"REFUSED: the verdict in {where} is {verdicts[-1] if verdicts else 'missing'!r}, "
                    "not MATCHES PLAN. Fix the differences (or have the campaign-planner "
                    "change the plan to what the human accepted) and check again."), ""
        money = MONEY_SECTION.search(text)
        if not money or not money.group(1).strip():
            return (f"REFUSED: {where} has no '## Money and dates' section. The "
                    "campaign-verifier must read the budget and dates from the platform."), ""
        return "", " ".join(money.group(1).split())[:600]

    @tool
    def request_launch_approval(platform: str, ad_account: str, campaign: str,
                                daily_budget: float, currency: str, schedule: str,
                                total_budget: float = 0.0) -> str:
        """Ask the human to approve launching ONE campaign. Launching spends real money.

        Call it only after the campaign-verifier's CHECK SETTINGS says MATCHES
        PLAN. Give the values the verifier read on the platform, not the
        plan's. The human sees them and replies; only "approve" allows the
        launch, for that platform's next operator task only. Returns APPROVED,
        NOT APPROVED or REFUSED with the reason.

        Args:
            platform: the platform key, e.g. "meta".
            ad_account: the ad account's name and ID as shown on the platform.
            campaign: the campaign's name as shown on the platform.
            daily_budget: budget per day as a number. For a lifetime budget,
                the total divided by the number of days.
            currency: the ad account's currency code, e.g. "EGP".
            schedule: start and end, e.g. "2026-12-05 to 2026-12-31" or
                "from 2026-12-05, no end date".
            total_budget: the lifetime budget if the campaign has one, else 0.
        """
        platform = platform.strip().lower()
        if platform not in PLATFORMS:
            return f"REFUSED: unknown platform {platform!r}. Known: {', '.join(PLATFORMS)}."
        # isfinite: NaN passes every "<" and ">" comparison below.
        if not (math.isfinite(daily_budget) and daily_budget > 0):
            return "REFUSED: daily_budget must be the real daily budget, a number above 0."
        if not (math.isfinite(total_budget) and total_budget >= 0):
            return "REFUSED: total_budget must be the lifetime budget as a number, or 0."
        currency = currency.strip().upper()
        if max_daily_budget and budget_currency and currency != budget_currency:
            return (f"REFUSED: this installation's budget cap is in {budget_currency} "
                    f"(ADS_BUDGET_CURRENCY) and the campaign is in {currency or 'no currency'}; "
                    "they cannot be compared. Do not launch. Tell the human.")
        if max_daily_budget and daily_budget > max_daily_budget:
            ledger.record("refused_over_cap", platform=platform, campaign=campaign,
                          daily_budget=daily_budget, currency=currency, cap=max_daily_budget)
            return (f"REFUSED: {daily_budget:g} {currency} per day is above this "
                    f"installation's cap of {max_daily_budget:g} per day per campaign "
                    "(ADS_MAX_DAILY_BUDGET). Do not launch. Tell the human; only they can "
                    "raise the cap.")
        refusal, read_on_platform = verifier_read(platform)
        if refusal:
            return refusal
        total = f" ({total_budget:g} {currency} in total)" if total_budget else ""
        # Everything above runs again when the run resumes with the answer,
        # so nothing before this line may have a side effect that must happen once.
        reply = interrupt(
            "LAUNCH APPROVAL: this starts real ad spend.\n"
            f"  Platform:   {PLATFORMS[platform].label}\n"
            f"  Ad account: {ad_account}\n"
            f"  Campaign:   {campaign}\n"
            f"  Budget:     {daily_budget:g} {currency} per day{total}\n"
            f"  Schedule:   {schedule}\n"
            f"  The verifier read on the platform "
            f"(/{output_folder}/checks/{platform}.md): {read_on_platform}\n"
            "If the two disagree, do not approve.\n"
            'Reply "approve" to launch it now. Any other reply keeps it as a draft '
            "(you can write what to change).")
        approved = _word(reply) in APPROVE_WORDS
        ledger.record("launch_approved" if approved else "launch_not_approved",
                      platform=platform, ad_account=ad_account, campaign=campaign,
                      daily_budget=daily_budget, total_budget=total_budget,
                      currency=currency, schedule=schedule, reply=str(reply))
        if not approved:
            return (f"NOT APPROVED. The human replied: {reply}\nKeep the campaign as a "
                    "draft. Do not start a LAUNCH task for it.")
        ledger.approve(platform)
        return (f"APPROVED for {PLATFORMS[platform].operator}'s next task, if it starts "
                f"within {ledger.valid_minutes:g} minutes. Start it now in LAUNCH mode for "
                "this campaign only, with exactly these values.")

    return request_launch_approval


class PublishGuard(AgentMiddleware):
    """Keeps a browser agent from publishing while no launch is approved for it.

    One per browser agent. `platform` is the key whose approval lets this agent
    publish; None for an agent that must never publish (the verifier), whose
    gate therefore never opens.

    While the gate is closed, a `run` call is one of:
    - fine: a script that only opens or reads pages, or fills followed by at
      most one click / key press / selection on an element whose label, read
      from the last snapshot, does not look like publishing;
    - refused (an error to the agent, the human is not asked): a script that
      acts on the page, an action on an id from before the last click or
      script (by this agent or any other, in this call or one beside it), or
      more than one click in a call. Wizards keep a button's id
      while its label changes from "Next" to "Publish", so a label from an
      older snapshot proves nothing;
    - put to the human: a step whose label looks like publishing or switching on.
    """

    def __init__(self, ledger: LaunchLedger, *, platform: str | None, who: str):
        super().__init__()
        self.ledger, self.platform, self.who = ledger, platform, who
        # Snapshot id -> (its text, the texts of its clickable parents), and
        # the ledger's page version they were read at.
        self._labels: dict[str, tuple[str, list[str]]] | None = None
        self._labels_version = -1
        # Tool call id -> (the step put to the human, the page version then).
        # The question is decided once: on resume this code runs again, and
        # by then the labels may differ.
        self._asked: dict[str, tuple[str, int]] = {}

    def before_agent(self, state, runtime):
        """A new task starts without labels, whatever the last task saw."""
        self._labels = None
        return None

    async def abefore_agent(self, state, runtime):
        return self.before_agent(state, runtime)

    def _remember(self, result, version: int | None = None) -> None:
        """Keep the labels of the snapshot just taken: actions name elements only by id.

        version: the page version when the snapshot call began. If a click
        ran while the snapshot was being taken, the versions differ and the
        labels are never used.
        """
        labels, parents = {}, []  # parents: (indent, text) of the lines above, outermost first
        for line in str(getattr(result, "content", result)).splitlines():
            if not (m := SNAPSHOT_LINE.match(line)):
                continue
            indent, element_id, text = len(m.group(1)), m.group(2), m.group(3)
            while parents and parents[-1][0] >= indent:
                parents.pop()
            labels[element_id] = (text, [t for _, t in reversed(parents)
                                         if _role(t) in CLICKABLE_ROLES])
            parents.append((indent, text))
        self._labels = labels
        self._labels_version = self.ledger.page_version if version is None else version

    def _fresh_labels(self) -> dict:
        """The labels, if nothing has acted on the page since they were read; else none."""
        if self._labels is None or self._labels_version != self.ledger.page_version:
            return {}
        return self._labels

    @staticmethod
    def _acts(action) -> bool:
        """True for an action that can press a control (not a plain fill or hover)."""
        if not isinstance(action, dict):
            return True  # not a shape we can read: treat it as a click
        op = action.get("op")
        return op in ACTING_OPS or (op == "type" and "\n" in str(action.get("text", "")))

    @staticmethod
    def _publishing(action: dict, text: str, parents: list[str]) -> bool:
        """Does this action on an element with this label look like making ads live?"""
        role = _role(text)
        # The words of the element itself (unless it is a field one types
        # into) and of the button, link or switch it sits in.
        worded = ([] if role in INPUT_ROLES else [text]) + parents
        values = []  # what a `select` picks
        if action.get("op") == "select":
            raw = action.get("values")
            values = [str(v) for v in (raw if isinstance(raw, list) else [raw])]
        if any(PUBLISH_WORDS.search(t) for t in worded + values):
            return True
        # Picking "Active" from a status list switches the campaign on.
        picked = values + [t for t in [text, *parents] if _role(t) in PICK_ROLES]
        if any(RUNNING_STATUS.search(t) for t in picked):
            return True
        # A switch says "on/off", not what it switches: every toggle is asked about.
        if any(_role(t) == "switch" for t in [text, *parents]):
            return True
        # Enter in a form field can press the form's main button.
        return (action.get("op") == "press" and role not in SEARCH_ROLES
                and str(action.get("key", "")).strip().lower() in SUBMIT_KEYS)

    def _judge(self, args: dict) -> tuple[str, str] | None:
        """("ask", the step) | ("refuse", the rule) | None for a `run` call that is fine."""
        if args.get("code"):
            return ("refuse", SCRIPT_RULE) if ACTING_CALLS.search(args["code"]) else None
        actions = args.get("actions") or []
        acting = [a for a in actions if self._acts(a)]
        if not acting:
            return None
        if len(acting) > 1 or actions[-1] is not acting[0]:
            return "refuse", ONE_CLICK_RULE
        action = acting[0]
        label = (self._fresh_labels().get(str(action.get("id")))
                 if isinstance(action, dict) else None)
        if label is None:
            return "refuse", SNAPSHOT_RULE
        text, parents = label
        if self._publishing(action, text, parents):
            shown = " < ".join([text, *parents])
            return "ask", f"{action.get('op')} on [{action.get('id')}] {shown}"
        return None

    def _changes_page(self, args: dict) -> bool:
        """Can this `run` call change what the page shows? (Any script; any click.)"""
        return bool(args.get("code")) or any(self._acts(a) for a in args.get("actions") or [])

    def _blocked(self, request) -> ToolMessage | None:
        """None if this call may run; else the error to return instead of running it.

        There is no await in here, so two `run` calls of one model turn pass
        through one after the other: the first click to be let through bumps
        the page version, and the second finds its labels void.
        """
        call = request.tool_call
        if call["name"] != "run":
            return None
        args = call.get("args") or {}

        def error(text):
            return ToolMessage(tool_call_id=call["id"], name=call["name"], status="error",
                               content=text)

        if not self.ledger.approved(self.platform):
            asked = self._asked.get(call["id"])
            if asked is None:
                verdict = self._judge(args)
                if verdict is not None:
                    kind, step = verdict
                    if kind == "refuse":
                        return error(step)
                    asked = self._asked[call["id"]] = (step, self.ledger.page_version)
            if asked is not None:
                step, version = asked
                reply = interrupt(
                    f"PUBLISH CHECK: the {self.who} is about to do a browser step that may "
                    "publish or switch ads on or off, and no launch is approved for it.\n"
                    f"  Step: {step}\n"
                    'Reply "allow" to let this one step run. Any other reply blocks it.')
                self._asked.pop(call["id"], None)
                allowed = _word(reply) in ALLOW_WORDS
                self.ledger.record("guard_allowed" if allowed else "guard_blocked",
                                   agent=self.who, platform=self.platform, step=step,
                                   reply=str(reply))
                if not allowed:
                    return error(
                        "Blocked by the human: this step may publish or switch ads on or off, "
                        f"and no launch is approved. They replied: {reply}\nDo not try it "
                        "again in another way. Leave the campaign as it is, write what "
                        "happened in your log, and report it.")
                if version != self.ledger.page_version:
                    # Another step ran while the question was open: the id may
                    # now be a different control from the one the human allowed.
                    return error(PAGE_MOVED_RULE)
        if self._changes_page(args):
            self.ledger.page_changed()
        return None

    @staticmethod
    def _shape(result) -> str:
        """A snapshot's text without its ids, to compare two snapshots of one page."""
        return SNAPSHOT_ID.sub("", str(getattr(result, "content", result)))

    def _finished(self, request, started: int, result=None) -> None:
        """After the handler: void the labels after a click; keep a snapshot's labels."""
        call = request.tool_call
        if call["name"] == "run" and self._changes_page(call.get("args") or {}):
            # Bumped before the click and again after it: a snapshot that began
            # while the click was running is never taken as fresh.
            self.ledger.page_changed()
        elif call["name"] == "snapshot" and result is not None:
            self._remember(result, started)

    def wrap_tool_call(self, request, handler):
        if blocked := self._blocked(request):
            return blocked
        started, result = self.ledger.page_version, None
        try:
            result = handler(request)
            if request.tool_call["name"] == "snapshot":
                for _ in range(SETTLE_TRIES):
                    time.sleep(SETTLE_SECONDS)
                    earlier, result = result, handler(request)
                    if self._shape(earlier) == self._shape(result):
                        break
            return result
        finally:
            self._finished(request, started, result)

    async def awrap_tool_call(self, request, handler):
        if blocked := self._blocked(request):
            return blocked
        started, result = self.ledger.page_version, None
        try:
            result = await handler(request)
            if request.tool_call["name"] == "snapshot":
                # The last snapshot is the one returned: its ids are the live ones.
                for _ in range(SETTLE_TRIES):
                    await asyncio.sleep(SETTLE_SECONDS)
                    earlier, result = result, await handler(request)
                    if self._shape(earlier) == self._shape(result):
                        break
            return result
        finally:
            self._finished(request, started, result)


class BrowserTurns(AgentMiddleware):
    """On the lead: one browser task at a time, and an approval lasts one operator task.

    `operators` maps an operator's subagent name to its platform key;
    `browser_agents` names every subagent that uses the browser. There is one
    browser page, so two such tasks started in the same step take turns. When
    an operator's task returns, its platform's approval is withdrawn: an
    approval is for the LAUNCH task it was asked for, not for whatever that
    operator is asked to do in the following minutes.
    """

    def __init__(self, ledger: LaunchLedger, *, operators: dict[str, str], browser_agents):
        super().__init__()
        self.ledger, self.operators = ledger, dict(operators)
        self.browser_agents = set(browser_agents)
        self._turn = asyncio.Lock()

    def _who(self, request) -> str | None:
        call = request.tool_call
        who = (call.get("args") or {}).get("subagent_type") if call["name"] == "task" else None
        return who if who in self.browser_agents else None

    def _done(self, who: str) -> None:
        if platform := self.operators.get(who):
            self.ledger.revoke(platform)

    def wrap_tool_call(self, request, handler):
        # The browser tools are async only, so real runs use awrap_tool_call.
        who = self._who(request)
        try:
            return handler(request)
        except GraphBubbleUp:
            who = None  # a pause for the human: the approval is kept for the resume
            raise
        finally:
            if who:
                self._done(who)

    async def awrap_tool_call(self, request, handler):
        who = self._who(request)
        if who is None:
            return await handler(request)
        # A task that pauses for the human raises GraphBubbleUp out of this
        # block: the turn is given up while it waits, and the approval is kept
        # for its resume. A task that returns, fails or is cancelled ends it.
        try:
            async with self._turn:
                return await handler(request)
        except GraphBubbleUp:
            who = None
            raise
        finally:
            if who:
                self._done(who)
