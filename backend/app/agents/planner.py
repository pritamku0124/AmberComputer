"""UNDERSTAND + PLAN.

The planner turns a plain-English instruction into a PlanDraft:
  understanding, objectives, constraints, missing information, ordered steps.

Two ways to CHOOSE skills, one way to FINISH the plan:
  * detect_skills()  - transparent keyword rules (demo mode + fallback)
  * plan_with_llm()  - an AI model chooses from the SAME skill library;
                       every answer is validated, unknown skills are rejected
  * build_plan()     - shared: attachments, dependencies, ordering, constraints
So plans stay executable and auditable whichever path produced them.
"""
import re
from dataclasses import dataclass, field
from datetime import date

from app.agents.skills import SKILLS, Skill
from app.services import coverage as coverage_rules
from app.services.packages import check_package, package_phrase
from app.services.late import measure_for
from app.services.scope import quiet_request, vague_request
from app.services.thresholds import Threshold, mentions_lateness, parse_threshold

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "fourteen": 14, "fifteen": 15, "twenty": 20, "thirty": 30}


@dataclass
class PlannedStep:
    skill: Skill
    params: dict
    reason: str  # why this step is in the plan


@dataclass
class PlanDraft:
    title: str
    understanding: str
    objectives: list[str]
    constraints: list[str]
    missing_information: list[str]
    steps: list[PlannedStep] = field(default_factory=list)
    planner: str = "demo-rules"


Picked = dict[str, tuple[dict, str]]  # skill key -> (params, reason)


_ASKS = re.compile(r"\b(?:which|what|list|show|find|identify|how\s+many|are\s+there|is\s+there|any|count|tell\s+me)\b",
                   re.I)
_CHASES = (r"e-?mails?", r"follow[- ]?ups?", r"\bchase\b", r"\bremind", r"\bcontact\b", r"write to", r"\bnotify\b",
           r"gone quiet", r"\bunresponsive\b")
_INBOX = (r"\binbox\b", r"\btriage\b", r"\binbound\b", r"(?:new|recent|latest|incoming|unread|today'?s)\s+"
          r"(?:e-?mails?|replies|messages|mail)", r"what\s+(?:did|have)\s+(?:the\s+)?(?:vendors?|suppliers?)\s+"
          r"(?:say|said|reply|replied|send|sent|write|wrote)", r"check\s+(?:my\s+|the\s+|our\s+)?(?:e-?mails?|mail)\b",
          r"read\s+(?:my\s+|the\s+|our\s+)?(?:e-?mails?|mail|inbox)")


def _has(text: str, *patterns: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def threshold_rule(text: str) -> Threshold | None:
    """The plain-English lateness rule in the instruction ("more than a week late", "at least 5 working days"),
    read by app/services/thresholds.py so the planner, the ledger and the report agree on the edge cases.
    Only read where the request is about being late or about submittals and deliveries, and only when the number
    sits with a lateness word ("3 days late", "slipped by more than 10 days"). "Have not replied in more than 3
    days" is a reply age and "arrive within 10 days" is a look-ahead: neither is a lateness threshold, so neither
    filters the late items."""
    text = (text or "").lower()
    if not (mentions_lateness(text) or re.search(r"submittal|deliver|shipment|\bpos?\b|purchase order", text)):
        return None
    return parse_threshold(text, late_only=True)


def _days_threshold(text: str) -> int | None:
    """The calendar-day lower bound handed to the tools ("more than N days"): never drops an item the exact rule
    keeps. The exact rule (at least, within, working days ...) is applied again by the ledger."""
    rule = threshold_rule(text)
    if rule is None:
        return None
    return rule.min_exclusive or 0


def clean_package(raw: object) -> str | None:
    """The AI's package name, made safe: letters and SINGLE spaces only ("415 V switchgear" -> "v switchgear").
    Spaces must survive: gluing the words ("vswitchgear") matched no bid (found by AmberBench, Phase 7)."""
    if not isinstance(raw, str):
        return None
    return re.sub(r"\s+", " ", re.sub(r"[^a-z]", " ", raw.lower())).strip()[:40] or None


def _package(text: str, records: dict | None = None) -> str | None:
    """The package the request is about. General across word orders ("bids for the X package", "X package bids",
    "quotes for X"), multi-word names included. With the project's records (package names, quotation and
    specification titles, purchase order descriptions) every candidate is checked against them; there is no
    fixed list of equipment words. See app/services/packages.py."""
    return package_phrase(text, records=records)


def named_document_pick(named: dict | None) -> tuple[str, dict, str] | None:
    """(skill, params, reason) for a request that names a quotation it did not attach, or None.
    One match is read with review_attachments; several or none go to locate_document, which asks one
    question (listing them) or says plainly that none was found."""
    if not named:
        return None
    ms = named.get("matches") or []
    if len(ms) == 1:
        return ("review_attachments", {"document_ids": [ms[0]["id"]]},
                f"You named a quotation without attaching it; Amber found it in the project: {ms[0]['title']}.")
    return ("locate_document", {"phrase": (named.get("phrase") or "")[:200] or None,
                                "who": (named.get("who") or "")[:200] or None},
            "You named a quotation without attaching it, and " + (f"{len(ms)} project documents could be it, so "
                                                                   "Amber asks which one." if ms else
                                                                   "none was found in the project, so Amber says so."))


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
_DATE = (r"(\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9},?\s+\d{4}|[a-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?,?"
         r"\s+\d{4})")
_CURRENCY = {"$": "USD", "us$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP",
             "₹": "INR", "inr": "INR", "rs": "INR", "rs.": "INR"}
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "lakh": 1e5, "crore": 1e7}


def _parse_date(text: str) -> date | None:
    text = text.strip().lower().replace(",", "")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return date.fromisoformat(text)
        parts = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text).split()
        if parts[0].isdigit():  # 15 march 2027
            d, m, y = parts
        else:                   # march 15 2027
            m, d, y = parts
        return date(int(y), MONTHS[m[:3]], int(d))
    except (ValueError, KeyError, IndexError):
        return None


def parse_goal(instruction: str) -> dict:
    """Goal words in an instruction -> plan parameters. Only what is really written; nothing is guessed.
    'Get the 480 V switchgear package ordered by 2027-03-15 within budget USD 420,000' ->
    {order_by: '2027-03-15', budget: 420000.0, currency: 'USD', voltage_v: 480.0}"""
    text, goal = instruction.lower(), {}
    m = re.search(r"\border(?:ed)?\b[^.;]{0,60}?\bby\s+" + _DATE, text)
    if m and (d := _parse_date(m.group(1))):
        goal["order_by"] = d.isoformat()
    m = re.search(r"\b(?:deliver(?:ed|y)?|on site|arrive[sd]?)\b[^.;]{0,40}?\bby\s+" + _DATE, text)
    if m and (d := _parse_date(m.group(1))):
        goal["need_by"] = d.isoformat()
    m = re.search(r"\b(?:budget(?:\s+of)?|within|under|not exceeding|max(?:imum)?(?:\s+of)?)\s+(?:a\s+)?"
                  r"(?:budget\s+(?:of\s+)?)?(us\$|usd|eur|gbp|inr|rs\.?|[$€£₹])\s?(\d[\d,]*(?:\.\d+)?)\s*"
                  r"(k|thousand|million|m|lakh|crore)?\b", text)
    if m:
        goal["budget"] = float(m.group(2).replace(",", "")) * _SCALE.get(m.group(3) or "", 1)
        goal["currency"] = _CURRENCY[m.group(1)]
    m = re.search(r"\b(\d+(?:\.\d+)?)\s?(kv|v)\b", text)
    if m and goal:  # a voltage only matters as part of a goal
        goal["voltage_v"] = float(m.group(1)) * (1000 if m.group(2) == "kv" else 1)
    return goal


def _title(instruction: str) -> str:
    first = re.split(r"[,.;:]|\band\b", instruction.strip(), maxsplit=1)[0].strip()
    first = first[:1].upper() + first[1:]
    return first if len(first) <= 70 else first[:67].rstrip() + "…"


def _pick(picked: Picked, key: str, reason: str, **params) -> None:
    if key not in picked:
        picked[key] = (dict(params), reason)
    else:
        picked[key][0].update({k: v for k, v in params.items() if v is not None})


# ---------------------------------------------------------------- rules
def detect_skills(instruction: str, default_overdue_days: int = 0,
                  records: dict | None = None) -> tuple[Picked, int | None, str | None]:
    """Read the instruction with transparent keyword rules. `records` (app/services/packages.plan_context) are the
    project's own package names, document titles and a document the request names; without them the planner still
    works from the words alone."""
    text = instruction.lower()
    picked: Picked = {}

    def pick(key: str, reason: str, **params) -> None:
        _pick(picked, key, reason, **params)

    threshold = _days_threshold(text)
    package = _package(text, records)

    # "Which PO has no delivery record?": one general coverage skill (record A without related record B)
    if _ASKS.search(text) and (cov := coverage_rules.parse_coverage(text)):
        pick("check_record_coverage", "You asked which records have no related record, so Amber counts them from "
                                      "the records.", **cov)
        return picked, None, None

    # "Pull the commercial terms from the <vendor> quote" with nothing attached: find that document in the project
    if (doc := named_document_pick((records or {}).get("named_document"))):
        pick(doc[0], doc[2], **doc[1])
        return picked, None, None

    # Meeting minutes / action log, the briefing and the late-items-against-schedule view (app/general_skills.py)
    if _has(text, r"\bminutes\b", r"action\s+log", r"action\s+items?", r"actions?\s+(?:from|in)\s+(?:the\s+)?meeting"):
        pick("meeting_actions", "You asked about meeting actions, which are read from the minutes or action log.")
    if _has(text, r"need\s+to\s+know", r"\bbriefing\b", r"\boverview\b", r"what'?s\s+happening",
            r"what\s+should\s+i\s+(?:know|focus|look)", r"catch\s+me\s+up", r"where\s+do\s+we\s+stand",
            r"what\s+needs\s+(?:my\s+)?(?:attention|decision)"):
        pick("project_briefing", "You asked what you need to know, so Amber prepares a short briefing.")
    schedule_words = _has(text, r"activit", r"critical", r"\bfloat\b", r"holding\s+up", r"waiting\s+on", r"\bsite\b")
    impact_words = _has(text, r"\bimpact", r"dependenc", r"recover", r"mitigat", r"catch up", r"\bresolve\b",
                        r"programme", r"\bschedule\b")
    if (schedule_words and not impact_words and _has(text, r"\blate\b", r"overdue", r"behind", r"slip", r"delayed",
                                                     r"submittal")
            and not _has(text, r"\be-?mails?\b", r"\bchase\b", r"\bremind")):
        pick("link_late_items", "You asked how late items affect the work on site, so each is tied to the activities "
                                "it feeds.")

    if "submittal" in text and "link_late_items" not in picked:
        pick("find_overdue_submittals", "You asked about submittals.",
             min_days_overdue=threshold if threshold is not None else default_overdue_days)
    if _has(text, r"missing (document|file|drawing|submittal)", r"documents? (are|is) missing", r"\bunfiled\b"):
        pick("check_missing_documents", "You asked about missing documents.")
    if _has(text, r"deliver", r"shipment", r"dispatch", r"\bequipment\b", r"lead time"):
        pick("review_delivery_status", "You mentioned deliveries or equipment.")
    if _has(text, r"specification", r"\bspecs?\b", r"technical"):
        pick("check_technical_specs", "You asked to check technical specifications.", package=package)
    if _has(text, r"quot", r"\bbids?\b", r"tender", r"\boffers?\b", r"procurement package", r"compare .*supplier"):
        pick("compare_quotations", "You asked to compare supplier quotations.", package=package)
    if "link_late_items" not in picked and _has(text, r"schedule", r"programme", r"critical path", r"dependenc",
                                                r"\bimpact", r"\bresolve\b"):
        pick("analyse_schedule_impact", "You asked about schedule effects.")
    if _has(text, r"\brisks?\b"):
        pick("assess_risks", "You asked Amber to identify risks.")
    if _has(text, r"recover", r"mitigat", r"catch up", r"\bresolve\b"):
        pick("recovery_plan", "You asked for a way to recover or resolve delays.")
    if _has(text, r"recommend", r"\badvise\b", r"which supplier", r"best (supplier|offer)") and (
            "compare_quotations" in picked or package):
        pick("purchase_recommendation", "You asked for a purchase recommendation.", package=package)
        pick("compare_quotations", "Needed for the recommendation.", package=package)
    inbox = _has(text, *_INBOX) and not re.search(r"wait for", text)
    outbound = _has(text, r"\bchase\b", r"\bremind", r"follow[- ]?ups?", r"write to", r"\bcontact\b", r"\bnotify\b",
                    r"(?:draft|prepare|write|send|compose)\b[^.]{0,30}e-?mails?", r"e-?mails?\s+(?:the\s+|all\s+)?"
                    r"(?:vendors?|suppliers?)", r"gone quiet", r"\bresolve\b")
    if inbox:
        pick("triage_inbound_emails", "You asked Amber to read the vendor inbox, so each inbound email is "
                                      "classified and checked for fraud signs.")
    if (inbox and outbound) or (not inbox and _has(text, r"e-?mails?", *_CHASES[1:], r"\bresolve\b")):
        pick("draft_vendor_emails", "You asked Amber to contact vendors.")
    if _has(text, r"update (the )?(submittal )?(tracker|records?|register)"):
        pick("update_project_records", "You asked Amber to keep the records up to date.")
    if _has(text, r"vendor", r"supplier", r"responsible", r"subcontractor") and (
            "find_overdue_submittals" in picked or "review_delivery_status" in picked):
        pick("identify_responsible_vendors", "You asked who is responsible.")
    if (vague := vague_request(text)) and "identify_responsible_vendors" not in picked and not (
            {"check_record_coverage", "meeting_actions", "project_briefing", "link_late_items"} & set(picked)):
        # "who is ducking us", "what's stuck": casual wording about late items. Amber reads it as the vendors that owe
        # a late item and says so in one sentence at the top of the report.
        pick("identify_responsible_vendors", f"\"{vague['phrase']}\" is casual wording about late items, so Amber "
                                             "lists who owes what and says how it read the request.")
    return picked, threshold, package


# ---------------------------------------------------------------- shared finishing
def build_plan(picked: Picked, *, instruction: str, project_name: str, deadline: date | None,
               threshold: int | None, package: str | None, attachments: list[dict] | None = None,
               planner: str = "demo-rules", title: str | None = None, understanding: str | None = None,
               extra_missing: list[str] | None = None, named_document: dict | None = None) -> PlanDraft:
    text = instruction.lower()
    picked = {k: (dict(p), r) for k, (p, r) in picked.items()}

    def pick(key: str, reason: str, **params) -> None:
        _pick(picked, key, reason, **params)

    if attachments:
        pick("review_attachments", "You attached files to this job.", document_ids=[a["id"] for a in attachments])

    # A GOAL ("ordered by <date> within budget <X>") -> the whole procurement flow, up to a PO draft
    goal = parse_goal(instruction)
    if goal and (package or "compare_quotations" in picked):
        pick("compare_quotations", "Your goal needs the supplier offers compared.", package=package)
        pick("purchase_recommendation", "Your goal needs one offer chosen.", package=package, **goal)
        if goal.get("order_by") or goal.get("need_by"):
            pick("check_lead_times", "You gave a date, so each offer's delivery date is checked.", package=package,
                 **goal)
        if _has(text, r"\border(?:ed)?\b", r"\bbuy\b", r"\bprocure", r"\bpurchase order"):
            pick("draft_purchase_order", "You asked for the package to be ordered.", package=package, **goal)
    if not picked and re.search(r"this\s+week|next\s+7\s+days|coming\s+week", text) and not attachments:
        pick("project_briefing", "You asked about this week, so Amber prepares a short briefing.")  # never hijacks a job
    understood = any(k != "review_attachments" for k in picked) or bool(named_document and not attachments)
    if not understood and not attachments:
        pick("search_project_records", "Amber has no dedicated capability for this yet, so it starts by "
                                       "searching project records.", query=instruction)
        pick("investigate", "No dedicated capability matched, so the Analyst Agent works the question out from the "
                            "project records (it uses fixed rules when no AI model is available).")

    # Contacting vendors always means: send only after approval, then track replies
    if "draft_vendor_emails" in picked or "update_project_records" in picked:
        pick("draft_vendor_emails", "You asked Amber to contact vendors.")
        pick("send_approved_emails", "Emails are sent only after your approval.")
        pick("track_vendor_replies", "Amber keeps track of the replies.")

    # Add dependencies (a skill may need another skill's output)
    changed = True
    while changed:
        changed = False
        for key in list(picked):
            s = SKILLS[key]
            for req in s.requires:
                if req not in picked:
                    extra = {"package": package} if req in ("check_technical_specs", "compare_quotations") else {}
                    pick(req, f"Needed before '{s.title}'.", **extra)
                    changed = True
            if s.requires_any and not any(r in picked for r in s.requires_any):
                says_item = re.search(r"submittal|deliver|shipment|dispatch|equipment|\bpos?\b|purchase order", text)
                if not says_item:  # "chase whoever has gone quiet": no kind of item named, so look at both
                    pick("find_overdue_submittals", f"Needed before '{s.title}'.")
                pick("find_overdue_submittals" if "submittal" in text else "review_delivery_status",
                     f"Needed before '{s.title}'.")
                changed = True

    # A plain-English threshold ("more than a week late"): read once, applied exactly, and stated in the report
    rule = threshold_rule(text)
    if rule:
        measure = measure_for(instruction)
        had_sub, had_del = "find_overdue_submittals" in picked, "review_delivery_status" in picked
        exact_calendar = not rule.working and not rule.op2 and rule.op in (">", ">=")  # the tool's "more than N days" is exact
        keeps_lists = bool({"analyse_schedule_impact", "assess_risks", "recovery_plan"} & set(picked))
        if "identify_responsible_vendors" not in picked and "investigate" not in picked and (had_del or had_sub):
            # The ledger states how the threshold was read in the REPORT and adds the vendor side. It replaces the
            # delivery review (which cannot apply a threshold) and any submittal list the tool cannot read exactly.
            swap_del = had_del and not keeps_lists
            swap_sub = had_sub and not exact_calendar and not keeps_lists
            scope = "both" if had_del and had_sub else "deliveries" if had_del else "submittals"
            if swap_del:
                picked.pop("review_delivery_status")
            if swap_sub:
                picked.pop("find_overdue_submittals")
            pick("check_late_items", f"Your request has a threshold (\"{rule.phrase}\"), so Amber applies it exactly "
                                     "and shows the vendor side.", scope=scope, measure=measure,
                 threshold_rule=rule.as_dict())
        for key in ("find_overdue_submittals", "identify_responsible_vendors"):
            if key in picked:
                picked[key][0]["threshold_rule"] = rule.as_dict()
        if "identify_responsible_vendors" in picked:
            picked["identify_responsible_vendors"][0]["measure"] = measure
    elif "identify_responsible_vendors" in picked:
        picked["identify_responsible_vendors"][0]["measure"] = measure_for(instruction)

    pick("final_report", "Every job ends with a report and its evidence.")
    steps = sorted((PlannedStep(SKILLS[k], p, r) for k, (p, r) in picked.items()), key=lambda ps: ps.skill.rank)

    constraints = [f"Project: {project_name}"]
    if threshold is not None:
        constraints.append(rule.interpretation if rule else f"Only items more than {threshold} days overdue")
    if quiet_request(text) and "identify_responsible_vendors" in picked:
        from app.services.scope import QUIET_RULE
        constraints.append(QUIET_RULE)
    if package:
        constraints.append(f"Package: {package}")
    if deadline:
        constraints.append(f"Finish by {deadline.isoformat()}")
    if attachments:
        constraints.append(f"Use the {len(attachments)} attached file(s)")
    elif named_document and len(named_document.get("matches") or []) == 1:
        constraints.append(f"Read the document you named: {named_document['matches'][0]['title']}")
    if goal.get("budget"):
        constraints.append(f"Budget: {goal['currency']} {goal['budget']:,.0f}")
    if goal.get("order_by"):
        constraints.append(f"Order placed by {goal['order_by']}")
    if goal.get("need_by"):
        constraints.append(f"Delivered by {goal['need_by']}")
    if "draft_vendor_emails" in picked:
        constraints.append("No email is sent without your approval")
    if "draft_purchase_order" in picked:
        constraints.append("No purchase order is placed without your approval")
    constraints.append("Use only project records - never invent missing information")

    missing = list(extra_missing or [])
    if "find_overdue_submittals" in picked and threshold is None and _has(text, r"overdue|late"):
        days = picked["find_overdue_submittals"][0].get("min_days_overdue", 0)
        missing.append(f"No overdue threshold given - Amber will include submittals more than {days} days overdue "
                       "(you can change this default in Settings).")
    if rule is None and (other := parse_threshold(text)) and _has(
            text, r"not\s+(?:replied|responded|answered)|(?:no|without\s+a)\s+(?:reply|response)|gone\s+quiet|"
                  r"unanswered|haven'?t\s+(?:replied|responded)|silent"):
        missing.append(f"\"{other.phrase}\" is how long a vendor has been silent, not how late an item is, so Amber "
                       "did not use it to filter the late items. Each vendor's replies are checked against the "
                       "mailbox for every item instead.")
    if ("compare_quotations" in picked or "check_technical_specs" in picked) and not package:
        missing.append("No equipment package named - Amber will compare all available quotations.")
    if not understood:
        missing.append("Amber could not match this request to a specific capability. It will "
                       + ("read your attached files" if attachments else "search project records")
                       + " and report what it finds, rather than guess.")

    objectives = [s.skill.objective for s in steps]
    plain = instruction.strip().rstrip(".")
    understanding = understanding or (
        f"You want Amber to {plain[:1].lower()}{plain[1:]} for {project_name}. "
        f"Amber will do this in {len(steps)} steps"
        + (", asking for your approval before anything is sent." if "draft_vendor_emails" in picked else
           ", asking for your approval before anything is ordered." if "draft_purchase_order" in picked else ".")
    )
    if goal and "draft_purchase_order" in picked and not goal.get("budget"):
        missing.append("No budget given - Amber will use the budget in the specification, if it states one.")
    return PlanDraft(title or _title(instruction), understanding, objectives, constraints, missing, steps, planner)


def _usable(records: dict | None, attachments: list[dict] | None) -> dict | None:
    """Attached files win: a request that also names a document is about what was attached."""
    if records and attachments and records.get("named_document"):
        return {**records, "named_document": None}
    return records


def plan_instruction(instruction: str, project_name: str, deadline: date | None = None, *,
                     attachments: list[dict] | None = None, default_overdue_days: int = 0,
                     records: dict | None = None) -> PlanDraft:
    """Rule-based planner (demo mode, and the fallback when an AI model is unavailable)."""
    records = _usable(records, attachments)
    picked, threshold, package = detect_skills(instruction, default_overdue_days, records)
    return build_plan(picked, instruction=instruction, project_name=project_name, deadline=deadline,
                      threshold=threshold, package=package, attachments=attachments,
                      named_document=(records or {}).get("named_document"))


_CONDITION = re.compile(r"\b(?:(?:more|less|fewer|greater|longer|shorter) than|at (?:least|most)|over|under|"
                        r"top|above|below)\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b[^.?!,;]{0,20}",
                        re.I)
_TAKES_A_NUMBER = ("find_overdue_submittals", "draft_purchase_order", "purchase_recommendation", "investigate",
                   "check_late_items", "check_record_coverage", "identify_responsible_vendors")


def unapplied_condition(instruction: str, picked: dict) -> str | None:
    """A numeric condition in the question ("more than 10 days") that no chosen skill can apply, or None.
    Only these skills take a number; e.g. the delivery review lists EVERY delay and cannot filter."""
    m = _CONDITION.search(instruction)
    if not m or any(k in picked for k in _TAKES_A_NUMBER):
        return None
    return m.group(0).strip()


# ---------------------------------------------------------------- AI planner
PLANNER_SYSTEM = (
    "You are the planning module of Amber Computer, an AI construction project engineer. "
    "Choose which capabilities (skills) are needed to complete the user's instruction. You may ONLY use skill "
    "keys from the list provided - never invent skills. If the instruction needs something no skill provides, "
    "say so in missing_information instead of guessing. Never invent project facts. "
    "If no specific skill answers the question (e.g. cross-checking two tables, a custom summary, a look-ahead), "
    "choose `investigate` - the Analyst Agent then works it out from the records with tools."
)


def plan_with_llm(provider, instruction: str, project_name: str, deadline: date | None = None, *,  # noqa: ANN001
                  attachments: list[dict] | None = None, default_overdue_days: int = 0,
                  records: dict | None = None) -> PlanDraft:
    """Ask a language model to choose skills from the SAME library, then validate everything it says.
    Raises ProviderError if the model fails or answers with nothing usable."""
    from app.ai.providers import ProviderError

    records = _usable(records, attachments)
    choosable = {k: s for k, s in SKILLS.items() if k not in ("final_report", "review_attachments", "locate_document")}
    catalog = "\n".join(f"- {k}: {s.title}. {s.description}" for k, s in choosable.items())
    files = f"Attached files: {', '.join(a['title'] for a in attachments)}\n" if attachments else ""
    prompt = (
        f"Project: {project_name}\nInstruction: {instruction}\n{files}\nAvailable skills:\n{catalog}\n\n"
        "Return JSON with keys: title (max 70 chars), understanding (1-2 plain sentences addressed to the user), "
        "skills (list of {key, reason}), parameters ({min_days_overdue: integer or null, package: lower-case "
        "equipment word or null}), missing_information (list of short strings)."
    )
    data = provider.complete_json(PLANNER_SYSTEM, prompt)

    picked: Picked = {}
    rejected: list[str] = []
    for item in data.get("skills") or []:
        key = item.get("key") if isinstance(item, dict) else item
        reason = str(item.get("reason") or "Chosen by the AI planner.")[:200] if isinstance(item, dict) else \
            "Chosen by the AI planner."
        if key in choosable:
            picked[key] = ({}, reason)
        elif key:
            rejected.append(str(key)[:40])
    if not picked and not attachments:
        raise ProviderError("The AI planner chose no usable skills")

    params = data.get("parameters") or {}
    raw_t = params.get("min_days_overdue")
    threshold = int(raw_t) if isinstance(raw_t, (int, float)) and 0 <= raw_t <= 365 else None
    package = clean_package(params.get("package"))
    if records:  # the model's package must exist in the project's records; otherwise the rules' reading is used
        checked = check_package(package, records) if package else None
        package = checked or _package(instruction.lower(), records) or package
    rule = threshold_rule(instruction)  # the words decide, not the model's number: "at least 7" is not "more than 7"
    if rule:
        threshold = rule.min_exclusive or 0
    if "check_record_coverage" in picked:
        cov = coverage_rules.parse_coverage(instruction)
        if cov:
            picked["check_record_coverage"][0].update(cov)
        else:  # the model chose a skill whose parameters the question does not give: refuse, say so
            picked.pop("check_record_coverage")
            rejected.append("check_record_coverage (the question does not name two linked kinds of record)")
    if "check_late_items" in picked:
        picked["check_late_items"][0].update(scope="both", measure=measure_for(instruction),
                                             **({"threshold_rule": rule.as_dict()} if rule else {}))
    if not picked and not attachments:
        raise ProviderError("The AI planner chose no usable skills")
    if "find_overdue_submittals" in picked:
        picked["find_overdue_submittals"][0]["min_days_overdue"] = (
            threshold if threshold is not None else default_overdue_days)
    for k in ("check_technical_specs", "compare_quotations", "purchase_recommendation"):
        if k in picked:
            picked[k][0]["package"] = package
    if "search_project_records" in picked:
        picked["search_project_records"][0]["query"] = instruction

    named = (records or {}).get("named_document")
    if (doc := named_document_pick(named)):  # finding a named document is a lookup, not a judgement call
        picked = {doc[0]: (dict(doc[1]), doc[2])}
        package = None

    condition = unapplied_condition(instruction, picked)
    if condition:  # found by live AmberBench: "slipped by more than 10 days" was answered with ALL slipped deliveries
        picked["investigate"] = ({}, f"Your question has a condition (\"{condition}\") that the other steps "
                                     "cannot apply, so the Analyst Agent applies it to the records.")
    extra = [str(m)[:200] for m in (data.get("missing_information") or []) if m][:5]
    if rejected:
        extra.append(f"The AI suggested unknown skills that were ignored: {', '.join(rejected[:3])}.")
    return build_plan(picked, instruction=instruction, project_name=project_name, deadline=deadline,
                      threshold=threshold, package=package, attachments=attachments, planner=f"ai:{provider.label}",
                      title=str(data.get("title") or "")[:70] or None,
                      understanding=str(data.get("understanding") or "")[:600] or None, extra_missing=extra,
                      named_document=named)
