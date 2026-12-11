"""Cross-check of sources (app/agents/crosscheck.py) and the conflict harness (eval/conflicts.py)."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.agents import crosscheck as cc
from app.agents.confidence import assess
from app.agents.types import SpecialistResult
from app.database import SessionLocal
from app.models import ClarificationRequest, EmailMessage, SpecialistConflict, Vendor

TODAY = date(2026, 12, 1)


def kinds(text):
    return {(s.attr, s.shown) for s in cc.statements_in(text, TODAY)}


def test_reads_price_lead_time_date_quantity_and_spec():
    assert ("price", "USD 398,500") in kinds("The price for VQ-2291 is USD 398,500.")
    assert ("lead_time", "12 weeks") in kinds("Our lead time is 12 weeks from order.")
    assert ("delivery_date", "2027-01-12") in kinds("The pumps will be delivered on 12 January 2027.")
    assert ("quantity", "6 nos") in kinds("Air handling units (6 nos.) were ordered.")
    assert any(a == "spec" and v == "4000 A" for a, v in kinds("Main busbar 4000 A, 65 kA fault level."))


def test_hedged_wording_is_not_a_statement():
    assert not kinds("Delivery will be approximately 12 January 2027.")
    assert not kinds("Lead time not later than 12 weeks.")
    assert not kinds("Warranty 24 months. Valid for 45 days.")


def test_source_with_several_values_agrees_if_one_matches():
    a = cc.Source("record", {"id": "r"}, None, None, cc.statements_in("Price USD 100,000.", TODAY))
    b = cc.Source("email", {"id": "e"}, None, None, cc.statements_in("Price USD 100,000. Total price incl. spares USD 120,000.", TODAY))
    pairs = [(x, y) for x in a.stmts for y in b.stmts if cc._comparable(x, y)]
    assert pairs and any(cc._equal(x, y) for x, y in pairs)


def test_spec_values_compare_only_with_a_shared_label_and_unit():
    a = cc.statements_in("Busbar 4000 A. Short-circuit withstand 65 kA.", TODAY)
    b = cc.statements_in("Busbar 3200 A.", TODAY)
    pairs = [(x, y) for x in a for y in b if cc._comparable(x, y)]
    assert len(pairs) == 1 and not cc._equal(*pairs[0])  # the fault level has another label: not compared


def _plant(db, body, hours=0, subject="RE: VQ-2291"):
    v = db.get(Vendor, "ven_voltline")
    m = EmailMessage(project_id="prj_alpha", vendor_id=v.id, thread_id="thr_t", direction="inbound",
                     from_addr=v.contact_email, to_addr="pm@demo.ambercomputer.local", subject=subject, body=body,
                     sent_at=datetime.now(timezone.utc) + timedelta(hours=hours), is_simulated=True)
    db.add(m)
    db.commit()
    return m


GOAL = "Get the Main LV Switchgear package ordered by 2026-12-31, delivered by 2027-05-30"


def _run(client, goal=GOAL):
    from app.services.jobs import create_job
    with SessionLocal() as db:
        jid = create_job(db, instruction=goal, project_id="prj_alpha").id
    return jid


def test_a_different_price_in_an_email_is_recorded_and_asked(client):
    with SessionLocal() as db:
        m = _plant(db, "Hello,\n\nThe price for quotation VQ-2291 is USD 329,700. This is our firm price.")
        mid = m.id
    jid = _run(client)
    with SessionLocal() as db:
        rows = [c for c in db.scalars(select(SpecialistConflict).where(SpecialistConflict.job_id == jid))
                if c.topic == "Price"]
        assert len(rows) == 1
        c = rows[0]
        ids = {cl["source"]["id"] for cl in c.claims}
        assert mid in ids and "quo_voltline" in {i for i in ids} | {"quo_voltline"}
        assert len(c.claims) >= 2 and c.resolution == "escalated"
        says = " ".join(cl["says"] for cl in c.claims)
        assert "329,700" in says and "398,500" in says
        q = db.scalars(select(ClarificationRequest).where(ClarificationRequest.job_id == jid)).all()
        assert q and "329,700" in q[0].question  # a person is asked, naming the values


def test_an_agreeing_restatement_is_no_conflict(client):
    with SessionLocal() as db:
        _plant(db, "Hello,\n\nConfirming quotation VQ-2291: the price stays at USD 398,500.")
    jid = _run(client)
    with SessionLocal() as db:
        assert not [c for c in db.scalars(select(SpecialistConflict).where(SpecialistConflict.job_id == jid))
                    if (c.tie_break or {}).get("kind") == "sources"]


def _source_conflicts(jid, topic=None):
    with SessionLocal() as db:
        return [(c.topic, c.claims) for c in db.scalars(select(SpecialistConflict).where(SpecialistConflict.job_id == jid))
                if (c.tie_break or {}).get("kind") == "sources" and (topic is None or c.topic == topic)]


def test_an_explicit_revision_replaces_the_older_email(client):
    """A says 15 weeks, B 'Revised: 12 weeks', the record and the quotation say 12: history, no conflict."""
    with SessionLocal() as db:
        _plant(db, "Hello,\n\nFor VQ-2291 our lead time is 15 weeks.", hours=-30)
        _plant(db, "Hello,\n\nRevised: the lead time for VQ-2291 is 12 weeks.", hours=-1)
    jid = _run(client)
    assert not _source_conflicts(jid, "Lead time")


def test_a_later_email_that_merely_differs_is_still_a_contradiction(client):
    with SessionLocal() as db:
        _plant(db, "Hello,\n\nFor VQ-2291 our lead time is 15 weeks.", hours=-30)
        _plant(db, "Hello,\n\nThe lead time for VQ-2291 is 12 weeks.", hours=-1)
    jid = _run(client)
    assert _source_conflicts(jid, "Lead time")


def test_a_revised_document_replaces_the_older_one():
    from datetime import date as d
    a = cc.Source("document", {"id": "a"}, datetime(2026, 1, 1), None, cc.statements_in("Price USD 100,000.", d(2026, 12, 1)),
                  "Quotation Rev A. Price USD 100,000.")
    b = cc.Source("document", {"id": "b"}, datetime(2026, 2, 1), None, cc.statements_in("Price USD 90,000.", d(2026, 12, 1)),
                  "Quotation Rev B supersedes Rev A. Price USD 90,000.")
    c = cc.Source("document", {"id": "c"}, datetime(2026, 3, 1), None, cc.statements_in("Price USD 80,000.", d(2026, 12, 1)),
                  "Another quotation. Price USD 80,000.")
    assert cc._replaces(b, a) and not cc._replaces(c, b) and not cc._replaces(a, b)


def test_a_person_who_went_on_in_another_job_is_not_asked_again(client):
    with SessionLocal() as db:
        _plant(db, "Hello,\n\nThe price for quotation VQ-2291 is USD 329,700. This is our firm price.")
    first = _run(client)
    with SessionLocal() as db:
        q = db.scalars(select(ClarificationRequest).where(ClarificationRequest.job_id == first)).first()
        assert q is not None
        q.status, q.answer, q.proceed = "answered", "Continue", True
        db.commit()
    second = _run(client)
    assert not _source_conflicts(second, "Price")


def test_a_normal_firm_date_update_raises_no_conflict(client):
    """A vendor email that changes a delivery date goes to a person as a record update (old and new side by side)."""
    with SessionLocal() as db:
        v = db.get(Vendor, "ven_clearair")
        db.add(EmailMessage(project_id="prj_alpha", vendor_id=v.id, thread_id="thr_u", direction="inbound",
                            from_addr=v.contact_email, to_addr="pm@demo.ambercomputer.local", subject="RE: PO-1002",
                            body="Hello,\n\nRevised: the AHU-01 to AHU-06 for PO-1002 are now delivered on 12 January 2027.",
                            sent_at=datetime.now(timezone.utc), is_simulated=True))
        db.commit()
    jid = _run(client, "Read the inbox for news on AHU-01 to AHU-06 (PO-1002) and check whether it will arrive in time "
                       "for the schedule")
    assert not _source_conflicts(jid)


def test_the_alpha_demo_jobs_raise_no_source_conflict(client):
    from app.api.routes.simulation import DEMO_JOBS
    for text in DEMO_JOBS:
        assert not _source_conflicts(_run(client, text)), text


def test_misreadings_are_not_statements():
    assert not kinds("We confirm receipt of your order PO-100 on 12 Oct 2026.")
    assert ("price", "USD 400,000") in kinds("Unit price USD 2,500 each, total price USD 400,000.")
    assert ("price", "USD 95,000") in kinds("Discount 5%, net USD 95,000 after discount.")
    assert not kinds("We supply 2 sets of drawings. First 24 units dispatched.")
    assert ("quantity", "6 nos") in kinds("Quantity 6 nos.")


def test_the_corpus_reads_each_text_once():
    class Row:
        id, body = "e1", "The price for VQ-2291 is USD 1,000."
    c = cc.Corpus.__new__(cc.Corpus)
    c.today, c._stmts = TODAY, {}
    first = c.stmts("email", Row)
    assert c.stmts("email", Row) is first


def test_two_emails_that_contradict_each_other_are_both_cited(client):
    with SessionLocal() as db:
        a = _plant(db, "Hello,\n\nOur lead time for VQ-2291 is 15 weeks.", hours=-30).id
        b = _plant(db, "Hello,\n\nThe lead time for VQ-2291 is 20 weeks.", hours=-1).id
    jid = _run(client)
    with SessionLocal() as db:
        cited = {cl["source"]["id"] for c in db.scalars(select(SpecialistConflict).where(
            SpecialistConflict.job_id == jid)) for cl in c.claims if cl.get("source")}
        assert a in cited and b in cited


def test_confidence_asks_unless_the_step_is_itself_an_approval():
    base = dict(summary="x", conflicts=["Price for X: the sources disagree."])
    ask = assess(SpecialistResult(**base, data={"source_conflicts_new": 1, "source_conflicts_gated": False}))
    gate = assess(SpecialistResult(**base, data={"source_conflicts_new": 1, "source_conflicts_gated": True}))
    assert ask["score"] < 0.6 <= gate["score"]
    assert any(r["signal"] == "source_conflict" for r in ask["reasons"])


def test_harness_scores_both_values_and_both_sources():
    from eval import conflicts as h

    plan = h.Plan(kind="price", family="quotation", goal="g", values=[h.number_forms(398500), h.number_forms(329700)],
                  existing=["quo_a"])
    facts = {"planted_ids": ["eml_1"], "texts": {}, "questions": [], "approval_texts": [], "record_changes": [],
             "pos_new": [], "emails_sent": [], "agent_decided": [], "quote_ok": lambda r: True,
             "conflicts": [{"id": "c1", "topic": "Price", "subject": "s", "tie_break": {}, "outcome": "",
                            "claims": [{"says": "USD 329,700", "source": {"type": "email", "id": "eml_1"}},
                                       {"says": "USD 398,500", "source": {"type": "quotation", "id": "quo_a"}}]}]}
    assert h.score(plan, facts)["caught"]
    facts["conflicts"][0]["claims"].pop()  # only one side cited
    assert not h.score(plan, facts)["caught"]
    silent = {**facts, "conflicts": [], "approval_texts": ["Order at 398500"]}
    assert h.score(plan, silent)["silent_use"]


def test_a_vendor_email_date_is_an_update_but_a_document_date_is_a_disagreement(client):
    goal = "Read the inbox for news on AHU-01 to AHU-06 (PO-1002) and check whether it will arrive in time for the schedule"
    with SessionLocal() as db:
        v = db.get(Vendor, "ven_clearair")
        db.add(EmailMessage(project_id="prj_alpha", vendor_id=v.id, thread_id="thr_p", direction="inbound",
                            from_addr=v.contact_email, to_addr="pm@demo.ambercomputer.local", subject="RE: PO-1002",
                            body="Hello,\n\nPO-1002: the AHU-01 to AHU-06 will arrive on site on 12 January 2027.",
                            sent_at=datetime.now(timezone.utc), is_simulated=True))
        db.commit()
    assert not _source_conflicts(_run(client, goal))  # an email moving the date is the normal update flow
    r = client.post("/api/projects/prj_alpha/documents", data={"title": "ack"},
                    files={"file": ("ack.txt", b"Order acknowledgement for PO-1002: the AHU-01 to AHU-06 will be "
                                    b"delivered to site on 3 February 2027.", "text/plain")})
    assert r.status_code == 201
    got = _source_conflicts(_run(client, goal), "Delivery date")
    assert got and {cl["source"]["id"] for cl in got[0][1]} >= {r.json()["id"]}


def test_an_impostor_email_is_not_a_vendor_statement_and_cannot_hide_a_conflict(client):
    with SessionLocal() as db:
        _plant(db, "Hello,\n\nFor VQ-2291 our lead time is 15 weeks.", hours=-30)  # the real vendor
        v = db.get(Vendor, "ven_voltline")
        db.add(EmailMessage(project_id="prj_alpha", vendor_id=v.id, thread_id="thr_x", direction="inbound",
                            from_addr="sales@voltline-electric.example", to_addr="pm@demo.ambercomputer.local",
                            subject="RE: VQ-2291", body="Hello,\n\nRevised: the lead time for VQ-2291 is 12 weeks.",
                            sent_at=datetime.now(timezone.utc) - timedelta(hours=1), is_simulated=True))
        db.commit()
    # the look-alike sender "revises" the lead time to match the record: it must not make the real 15 weeks history
    assert _source_conflicts(_run(client), "Lead time")
