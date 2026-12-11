"""The capability library.

Amber does not have one fixed workflow per job type. Instead it has a library of
*skills* (capabilities). The planner chooses the skills an instruction needs,
adds anything they depend on (`requires`) and orders them by `rank`.
Different instructions -> different combinations -> different plans.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Skill:
    key: str
    title: str
    description: str
    specialist: str | None  # None = Amber (the coordinator) does it itself
    rank: int  # natural order inside a plan
    objective: str  # how the objective reads in the plan
    why: str  # why this specialist is chosen (shown in Specialist Activity)
    tools: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    requires_any: tuple[str, ...] = field(default=())  # at least one of these (added if none present)


SKILLS: dict[str, Skill] = {s.key: s for s in [
    Skill("review_attachments", "Read the attached files",
          "Read each file you attached, extract its key content and any measurable requirements.",
          "document", 3, "Understand the attached files",
          "Document Intelligence reads PDFs, Word, Excel and text files.", ("read_document", "extract_spec_requirements")),
    Skill("locate_document", "Find the document you named",
          "You named a quotation without attaching it. Amber looks for it among the project documents: if several "
          "could be the one, it asks one question listing them; if none is, it says so plainly.",
          "analyst", 4, "Find the document you named in the project",
          "The Analyst Agent looks across the project's records and documents.", ("search_documents",)),
    Skill("search_project_records", "Search project records",
          "Search documents and records related to the request and summarise what is available.",
          "document", 5, "Find relevant project information",
          "Document Intelligence reads and searches project files.", ("search_documents", "read_document")),
    Skill("check_technical_specs", "Check the technical specification",
          "Find the relevant specification section and extract its measurable requirements.",
          "document", 10, "Establish the technical requirements",
          "Document Intelligence extracts requirements from specifications.",
          ("search_documents", "extract_spec_requirements")),
    Skill("find_overdue_submittals", "Find overdue submittals",
          "Read the submittal tracker and compare each due date with today.",
          "document", 20, "Identify overdue submittals",
          "Document Intelligence reads the submittal tracker.", ("read_submittal_tracker", "find_overdue_items")),
    Skill("check_missing_documents", "Check for missing documents",
          "Look for submittals marked as sent whose files are not in the document register.",
          "document", 25, "Identify missing documents",
          "Document Intelligence cross-checks the tracker against the document register.",
          ("read_submittal_tracker",)),
    Skill("review_delivery_status", "Check equipment deliveries",
          "Compare planned and revised delivery dates on every purchase order.",
          "procurement", 30, "Identify delayed deliveries",
          "The Procurement Agent owns purchase orders and delivery records.",
          ("read_purchase_orders", "read_delivery_records")),
    Skill("meeting_actions", "Read the meeting action items",
          "Read the action items in the meeting minutes or action log: owner, action, due date, and whether each is "
          "done, due today, overdue or in the future.",
          "schedule", 22, "List the meeting action items and their status",
          "Schedule Intelligence reads dates and tracks what is due.", ("read_meeting_actions",)),
    Skill("check_late_items", "Check late items against the vendor mailbox",
          "List the late submittals and delayed deliveries that meet the threshold you gave (read exactly: 'more than' "
          "is not 'at least'), with each vendor, days late, any reminder sent and any reply.",
          "communication", 28, "Identify late items and where each vendor stands",
          "The Communication Agent knows the mailbox: who was chased and who answered.",
          ("get_vendors", "search_emails")),
    Skill("check_record_coverage", "Check which records have no related record",
          "Answer 'which A has no B' (for example purchase orders with no delivery record) by counting the records, "
          "and say how many others do have one.",
          "analyst", 29, "Find records with no related record",
          "The Analyst Agent counts records across tables.", ("query_records",)),
    Skill("triage_inbound_emails", "Triage inbound vendor emails",
          "Read each recent inbound email: firm date, vague or conditional, partial promise, unrelated or suspicious. "
          "Firm dates become proposed record updates for your approval; suspicious emails are flagged and never "
          "acted on.",
          "communication", 48, "Read the vendor inbox safely",
          "The Communication Agent reads vendor mail and checks who really sent it.", ("search_emails",)),
    Skill("compare_quotations", "Compare supplier quotations",
          "Check every quotation against each specification requirement, the budget and the delivery need.",
          "procurement", 40, "Compare supplier offers against requirements",
          "The Procurement Agent analyses quotations and pricing.", ("list_quotations",),
          requires=("check_technical_specs",)),
    Skill("check_lead_times", "Check delivery dates with two specialists",
          "Ask two independent lead-time specialists when each offer would arrive, compare their answers, "
          "re-check the bid itself when they disagree, and ask you when it matters.",
          None, 45, "Check that the delivery date can be met",
          "Amber (the conductor) asks two independent specialists and settles disagreements itself.",
          ("estimate_lead_time",), requires=("compare_quotations",)),
    Skill("identify_responsible_vendors", "Identify responsible vendors",
          "Match each issue to its vendor, find contact details and the latest correspondence.",
          "communication", 50, "Identify who is responsible and how to reach them",
          "The Communication Agent finds vendor contacts and correspondence.", ("get_vendors", "search_emails"),
          requires_any=("find_overdue_submittals", "review_delivery_status")),
    Skill("analyse_schedule_impact", "Check construction schedule impact",
          "Recalculate the schedule with revised delivery dates and trace affected activities.",
          "schedule", 60, "Understand the effect on the construction schedule",
          "Schedule Intelligence analyses dependencies and delays.", ("read_schedule", "calculate_delay_impact"),
          requires=("review_delivery_status",)),
    Skill("investigate", "Work it out with project data",
          "For questions no other skill answers (cross-checking tables, custom summaries, look-aheads, counts): "
          "the Analyst Agent queries the project records step by step and answers with evidence.",
          "analyst", 65, "Answer the question from project records",
          "The Analyst Agent can answer new kinds of questions by querying records itself.",
          ("query_records", "get_today", "days_between")),
    Skill("link_late_items", "Tie late items to the activities they hold up",
          "Link each late submittal and late delivery to the schedule activities it feeds, with the gap, the float "
          "and whether it is on the critical path, ranked by impact.",
          "schedule", 62, "Rank late items by the activities they hold up",
          "Schedule Intelligence knows which activities depend on which items.", ("link_late_items",)),
    Skill("project_briefing", "Brief me on what needs attention",
          "A short briefing, decisions first: approvals waiting, suspicious emails, deadlines, late items and the "
          "deliveries threatening work.",
          "schedule", 66, "Brief the project manager on what needs attention",
          "Schedule Intelligence has the dates and the dependencies.", ("project_briefing",)),
    Skill("assess_risks", "Assess project risks",
          "Combine all findings into a ranked risk register.",
          "risk", 70, "Rank the resulting project risks",
          "Risk Intelligence evaluates likelihood and impact."),
    Skill("purchase_recommendation", "Prepare a purchase recommendation",
          "Recommend the supplier that meets the specification and budget, noting open questions.",
          "procurement", 80, "Recommend a supplier", "The Procurement Agent prepares purchase recommendations.",
          requires=("compare_quotations",)),
    Skill("recovery_plan", "Prepare a recovery recommendation",
          "Propose ways to recover the schedule delay for the project team to decide on.",
          "schedule", 85, "Propose schedule recovery options",
          "Schedule Intelligence understands which activities can be accelerated.",
          requires=("analyse_schedule_impact",)),
    Skill("draft_purchase_order", "Draft the purchase order",
          "Prepare the purchase order for the recommended offer, within the budget, and ask you to approve it. "
          "Nothing is ordered without your approval.",
          "procurement", 88, "Place the order (after approval)",
          "The Procurement Agent prepares purchase orders.", ("issue_purchase_order",),
          requires=("purchase_recommendation",)),
    Skill("draft_vendor_emails", "Prepare vendor follow-up emails",
          "Write a follow-up email for each responsible vendor and ask you to approve sending it.",
          "communication", 90, "Prepare vendor follow-ups", "The Communication Agent prepares emails.",
          ("draft_email",), requires=("identify_responsible_vendors",)),
    Skill("send_approved_emails", "Send approved emails",
          "Send only the emails you approved. Nothing is sent without approval.",
          "communication", 91, "Contact vendors after approval",
          "The Communication Agent sends approved emails.", ("send_email",), requires=("draft_vendor_emails",)),
    Skill("track_vendor_replies", "Track vendor replies",
          "Wait for vendor replies and record what they say.",
          "communication", 92, "Track vendor responses", "The Communication Agent tracks replies.",
          ("search_emails",), requires=("send_approved_emails",)),
    Skill("update_project_records", "Update project records",
          "Record vendor-promised dates and changed delivery dates - only after your approval.",
          "document", 93, "Keep project records up to date",
          "Document Intelligence maintains the submittal tracker and records.",
          ("update_project_record",), requires=("track_vendor_replies",)),
    Skill("final_report", "Prepare final report",
          "Summarise results, decisions and open items with supporting evidence.",
          None, 100, "Report the results with evidence", "Amber writes the report itself."),
]}
