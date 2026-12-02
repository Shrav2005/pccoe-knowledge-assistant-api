"""Answering pipeline with a (mocked) model: query generation, decomposition, clarification, failure modes, strategy outages,
and the scanned-PDF -> OCR -> chunk -> index -> answer flow."""
import io

import pymupdf
import pytest
from sqlalchemy import select, text

from app.answer import service
from app.db.models import DocumentUnit, Source
from app.db.session import session_scope
from app.ingestion import ocr, parsers, pipeline
from app.jobs import queue, tasks
from app.providers import llm
from app.retrieval import search
from tests.test_retrieval_api import corpus  # noqa: F401  (fixture reuse)


def plan_json(question, subqs, answer_type="rule", clar=False):
    return {"normalized": question, "language": "en", "intent": question, "answer_type": answer_type,
            "complexity": "complex" if len(subqs) > 1 else "simple",
            "entities": {"persons": [], "departments": [], "programmes": [], "document_types": [], "years": [], "identifiers": []},
            "needs_clarification": clar, "clarification": "Which fee do you mean?" if clar else "",
            "subquestions": [{"question": q, "queries": [{"text": t, "type": ty} for t, ty in qs]} for q, qs in subqs],
            "backup_queries": []}


@pytest.fixture()
def model(monkeypatch):
    """A fake Gemini: the planner returns the JSON set by the test; the composer returns the configured answer or error."""
    state = {"plan": None, "answer": "Students need 75 percent attendance [1].", "error": None}
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: state["plan"])

    def fake_full(prompt, **kw):
        if state["error"]:
            raise llm.LLMUnavailable("simulated", state["error"])
        return llm.Generation(state["answer"], "mock-model", "STOP", False, [{"model": "mock-model", "kind": "ok"}])

    monkeypatch.setattr(llm, "generate_full", fake_full)
    return state


def test_generated_queries_and_decomposition(corpus, model):
    model["plan"] = plan_json("attendance rules and appeals", [
        ("What is the minimum attendance requirement?", [("minimum attendance percentage", "semantic"),
                                                         ("attendance eligibility end semester examination", "section")]),
        ("How can results be appealed?", [("grievances about results appeal Controller of Examinations", "semantic")])])
    model["answer"] = "Minimum attendance is 75 percent [1]. Result grievances go to the Controller of Examinations within 15 days [2]."
    res = service.answer("attendnce rules and how to appeal results?")
    tr = res["trace"]
    assert tr["plan"]["source"] == "llm" and len(tr["plan"]["subquestions"]) == 2
    tops = [g["top"][0]["unit"] for g in tr["retrieval"]["groups"]]
    assert tops == [20, 40]  # each sub-question found its own page
    assert res["meta"]["route"] == "rag" and res["meta"]["evidence_status"] == "grounded"
    assert {c["page"] for c in res["citations"]} == {20, 40}
    assert tr["validation"]["subquestions_covered"] == "2/2"


def test_clarification_comes_from_planner(corpus, model):
    model["plan"] = plan_json("what is the fee", [("fee", [("fee", "keyword")])], clar=True)
    res = service.answer("what is the fee")
    assert res["meta"]["route"] == "clarify" and "Which fee" in res["answer"]


@pytest.mark.parametrize("kind,phrase", [("quota_exhausted", "quota"), ("timeout", "timed out"), ("empty", "empty")])
def test_generation_failures_fall_back_to_cited_excerpts(corpus, model, kind, phrase):
    model["plan"] = plan_json("minimum attendance", [("minimum attendance", [("minimum attendance percentage", "semantic")])])
    model["error"] = kind
    res = service.answer(f"minimum attendance requirement ({kind})")
    assert res["meta"]["route"] == "rag-extractive" and res["citations"]
    assert phrase in res["answer"] and res["trace"]["llm"]["error"] == kind


def test_planner_failure_uses_deterministic_queries(corpus, monkeypatch):
    monkeypatch.setattr(llm, "enabled", lambda: True)

    def boom(*a, **k):
        raise llm.LLMUnavailable("down", "unavailable")

    monkeypatch.setattr(llm, "generate_json", boom)
    monkeypatch.setattr(llm, "generate_full", boom)
    res = service.answer("minimum attendance requirement for exams")
    assert res["trace"]["plan"]["source"] == "fallback" and res["citations"]


def test_vector_outage_keeps_answering(corpus, monkeypatch):
    def down(*a, **k):
        raise RuntimeError("vector index unavailable")

    monkeypatch.setattr(search, "vector", down)
    res = service.answer("minimum attendance percentage for the end semester examination")
    assert res["citations"] and res["trace"]["retrieval"]["vector_available"] is False


def test_unknown_information_is_admitted(corpus, model):
    model["plan"] = plan_json("canteen menu prices", [("canteen menu prices", [("canteen menu price list", "semantic")])])
    model["answer"] = "NOT_IN_SOURCES"
    res = service.answer("What is the canteen menu price list?")
    assert res["meta"]["route"] == "abstain" and "couldn" in res["answer"].lower()


def test_quote_verification(corpus, model):
    model["plan"] = plan_json("minimum attendance", [("minimum attendance", [("minimum attendance percentage", "semantic")])])
    model["answer"] = 'The rule says "students must attend every single lecture without exception" [1].'
    res = service.answer("quote the attendance rule")
    assert res["trace"]["validation"]["unverified_quotes"] == 1


# ---------------------------------------------------------------- scanned PDF -> OCR -> index -> answer

def scanned_fee_pdf() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1600, 700), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 40)
    except OSError:
        font = ImageFont.load_default(size=40)
    lines = ["First Year B.Tech NRI Fee Structure 2026-27", "Category        Tuition Fee      Total",
             "NRI                 450000           475000", "Payment by demand draft only"]
    for i, ln in enumerate(lines):
        d.text((60, 60 + i * 120), ln, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc = pymupdf.open()
    pg = doc.new_page(width=800, height=350)
    pg.insert_image(pg.rect, stream=buf.getvalue())
    return doc.tobytes()


def test_scanned_pdf_is_ocrd_indexed_and_answerable(clean_db):
    if not ocr.available():
        pytest.skip("OCR engine not installed")
    data = scanned_fee_pdf()
    url = "https://www.pccoepune.com/pdf/fee-structure-2026-27/First-Year-NRI-test.pdf"
    parsed = parsers.parse("pdf", data, url)
    assert parsed.units[0].status == "needs_ocr"
    with session_scope() as s:
        src = Source(url=url, domain="www.pccoepune.com", status="parsed")
        s.add(src)
        s.flush()
        doc = pipeline.upsert_document(s, src, parsed, data=data, fmt="pdf", storage_path=pipeline.store_file(src, data, "pdf"),
                                       rendered_path=None)
        doc_id = doc.id
    pipeline.finalize_document(doc_id)
    before = service.answer("NRI fee structure first year 2026-27")
    assert before["meta"]["route"] == "abstain" and before["meta"]["missing"] in ("ocr_queued", "ocr_running")
    tasks.ocr_document(doc_id)  # exactly what the OCR worker runs
    with session_scope() as s:
        unit = s.scalar(select(DocumentUnit).where(DocumentUnit.document_id == doc_id))
        assert unit.status in ("extracted", "low_confidence") and "450000" in unit.text.replace(",", "")
        assert s.scalar(text("SELECT indexing_status FROM sources WHERE url=:u"), {"u": url}) == "verified"
        assert s.scalar(text("SELECT count(*) FROM chunks WHERE document_id=:d"), {"d": doc_id}) > 0
    pipeline.embed_pending(document_id=doc_id)
    after = service.answer("NRI fee structure first year 2026-27")
    assert after["meta"]["route"] == "rag-extractive" and after["citations"][0]["page"] == 1
    assert "450000" in after["answer"].replace(",", "")


def test_corrupt_pdf_is_rejected_cleanly():
    with pytest.raises(Exception):
        parsers.parse("pdf", b"%PDF-1.4 this is not really a pdf", "https://x/broken.pdf")


def test_interrupted_jobs_are_recovered(clean_db):
    jid, _ = queue.enqueue("ocr", {})
    job = queue.claim("background")
    assert job.id == jid and queue.control_state(jid) == "running"
    assert queue.recover_stale(minutes=0) >= 1  # worker restart
    assert queue.control_state(jid) == "queued"


def test_person_contact_is_found_despite_spacing_and_distractors(corpus, model):
    from tests.test_retrieval_api import ingest
    from app.ingestion.types import Block, Unit

    ingest("https://www.pccoepune.com/equal-opportunity-cell1.php", "Equal Opportunity Cell",
           [Unit("section", 1, blocks=[Block("table", rows=[["Sr. No.", "Member Name", "Department", "Mobile No.", "Email ID."],
                                                            ["8", "Mr.AbhishekRaut", "Computer", "9423773796", "abhishek.raut@pccoepune.org"],
                                                            ["9", "Mrs. Lata Raut", "Hostel", "8857975362", "lata.raut@gmail.com"]], header=True)])])
    ingest("https://www.pccoepune.com/contact-us.php", "Contact PCCOE",
           [Unit("section", 1, blocks=[Block("text", "Contact information for admissions: phone 020-27653168, email info@pccoepune.org")])])
    model["plan"] = plan_json("contact information for Abhishek Raut",
                              [("What is the contact information for Abhishek Raut?", [("Abhishek Raut contact information", "exact"),
                                                                                       ("faculty contact details email phone", "synonym")])],
                              answer_type="contact")
    model["plan"]["entities"]["persons"] = ["Abhishek Raut"]
    model["answer"] = "Mr. Abhishek Raut (Computer): 9423773796, abhishek.raut@pccoepune.org [1]."
    res = service.answer("mala abhishek raut yancha contact information de")
    top = res["trace"]["retrieval"]["groups"][0]["top"]
    assert top and top[0]["url"].endswith("equal-opportunity-cell1.php")
    assert all("contact-us" not in t["url"] for t in top)  # generic contact page is not used as evidence for a named person
    assert res["meta"]["route"] == "rag" and "9423773796" in res["answer"]


def test_college_wide_table_is_not_hidden_by_department_filter(corpus, model):
    """A cut-off table listing every branch is tagged with many departments; a 'cs' question must still reach it."""
    from tests.test_retrieval_api import ingest
    from app.ingestion.types import Block, Unit

    branches = ["MECH", "E&TC", "Computer", "IT", "Civil"]
    rows = [["Branch", ""] + [x for b in branches for x in (b, "", "")],
            ["Category", ""] + ["Round-1", "Round-2", "Round-3"] * len(branches),
            ["OPEN", "GOPENS"] + [f"{3584 + 100 * i + r} (98.9)" for i in range(5) for r in range(3)]]
    ingest("https://www.pccoepune.com/pdf/cutoff/FY-Btech-CutOff-2025-26.pdf", "FY B.Tech Cutoff A.Y.2025-26",
           [Unit("page", 1, blocks=[Block("text", "First Year B.Tech Cut Off Cap Round I to IV for Academic Year 2025-26"),
                                    Block("table", rows=rows, header=True)])], fmt="pdf")
    model["plan"] = plan_json("category wise cutoff for Computer Engineering",
                              [("What is the category-wise cutoff for Computer Engineering?",
                                [("Computer Engineering category wise cutoff CAP round", "semantic")])], answer_type="table")
    model["plan"]["entities"]["departments"] = ["Computer Engineering"]
    model["answer"] = "Computer, OPEN GOPENS Round-1: 3784 (98.9) [1]."
    res = service.answer("can you give me category wise cutoff for cs")
    urls_ = [t["url"] for t in res["trace"]["retrieval"]["groups"][0]["top"]]
    assert any("cutoff" in u.lower() for u in urls_), urls_
    assert res["meta"]["route"] == "rag"


def test_planner_outage_still_finds_rare_terms(corpus, monkeypatch):
    """With the AI planner down, the deterministic queries must still reach a document through its rare, informative words
    even when the question contains words the document never uses ('cs', 'wise')."""
    from tests.test_retrieval_api import ingest
    from app.ingestion.types import Block, Unit
    from app.retrieval import lexicon

    ingest("https://www.pccoepune.com/pdf/cutoff/FY-Btech-CutOff-2025-26.pdf", "FY B.Tech Cutoff A.Y.2025-26",
           [Unit("page", 1, blocks=[Block("text", "Pimpri Chinchwad College of Engineering. First Year B.Tech Cut Off CAP Round I to IV. "
                                                   "Category GOPENS Computer Round-1 3584 (98.92).")])], fmt="pdf")
    lexicon.refresh_lexicon()
    monkeypatch.setattr(llm, "enabled", lambda: True)

    def down(*a, **k):
        raise llm.LLMUnavailable("overloaded", "unavailable")

    monkeypatch.setattr(llm, "generate_json", down)
    monkeypatch.setattr(llm, "generate_full", down)
    res = service.answer("Can you tell me category wise cutoff for this college for cs")
    assert res["trace"]["plan"]["source"] == "fallback"
    urls_ = [t["url"] for t in res["trace"]["retrieval"]["groups"][0]["top"]]
    assert any("cutoff" in u.lower() for u in urls_[:2]), urls_  # tiny test corpus: IDF is noisy, the live index is checked separately


def test_recency_prefers_current_academic_year():
    from app.retrieval.search import _recency
    assert _recency(["2025-26"]) > _recency(["2022-23"])


def test_rounded_numbers_are_accepted_but_wrong_ones_are_not():
    from app.answer.citations import _rounded_forms
    forms = _rounded_forms({"98.9251126", "450000"})
    assert {"98.93", "98.9", "99"} <= forms and "98.95" not in forms and "97" not in forms


def test_relative_year_is_resolved_without_the_ai_planner(monkeypatch):
    from app.retrieval import planner
    monkeypatch.setattr(llm, "enabled", lambda: False)
    _, cur, prev = planner.academic_calendar()
    assert planner.build_plan("mechanical cha last year cutoff kiti hota?", []).academic_years == [prev]
    assert planner.build_plan("is saal ki fees kitni hai", []).academic_years == [cur]


def test_current_academic_year_note_is_not_flagged_but_invented_numbers_are():
    from app.answer.citations import validate
    from app.retrieval import planner
    from app.retrieval.search import Hit
    _, cur, _ = planner.academic_calendar()
    h = Hit(chunk_id=1, document_id=1, title="Cutoff 2025-26", url="https://x/c.pdf", heading="", section_ref="",
            content="OPEN / GOPENS - Computer - Round-1: 3584 (98.93)", unit_type="page", unit_number=1, category="",
            departments=[], academic_years=["2025-26"], semesters=[], file_format="pdf", meta={})
    ok, _, rep = validate(f"Round-1 cutoff is 3584 [1]. Data for {cur} is not published yet [1].", [h])
    assert rep["unsupported_numbers"] == 0 and "not verified" not in ok
    _, _, rep = validate("Round-1 cutoff is 4123 [1].", [h])
    assert rep["unsupported_numbers"] == 1


def _clar_hit(cid, doc, years=(), depts=(), rerank=0.9, title="Academic Calendar"):
    from app.retrieval.search import Hit
    return Hit(chunk_id=cid, document_id=doc, title=title, url=f"https://x/{doc}.pdf", heading="", section_ref="", content="x",
               unit_type="page", unit_number=1, category="", departments=list(depts), academic_years=list(years), semesters=[],
               file_format="pdf", meta={}, rerank=rerank)


def _clar_plan(**kw):
    from types import SimpleNamespace
    base = dict(is_followup=False, source="llm", varies_by=["academic_year"], academic_years=[], departments=[], semesters=[],
                language="en", analysis=SimpleNamespace(year_of_study=None, programmes=[]))
    base.update(kw)
    return SimpleNamespace(**base)


def _clar_ev(hits):
    from types import SimpleNamespace
    return SimpleNamespace(groups=[SimpleNamespace(hits=hits)])


def test_asks_which_year_when_sources_have_several_and_user_named_none():
    from app.answer import clarify
    ev = _clar_ev([_clar_hit(1, 10, ["2024-25"]), _clar_hit(2, 11, ["2026-27"]), _clar_hit(3, 12, ["2025-26"])])
    msg, opts = clarify.clarification(_clar_plan(), ev)
    assert opts == ["2026-27", "2025-26", "2024-25"] and "2026-27 (latest)" in msg
    assert "konta year" in clarify.clarification(_clar_plan(language="romanised-mr"), ev)[0]


def test_no_question_when_year_given_followup_single_variant_or_multi_year_table():
    from app.answer import clarify
    ev = _clar_ev([_clar_hit(1, 10, ["2024-25"]), _clar_hit(2, 11, ["2025-26"])])
    assert clarify.clarification(_clar_plan(academic_years=["2025-26"]), ev) is None   # user named the year
    assert clarify.clarification(_clar_plan(is_followup=True), ev) is None             # reply to our question
    assert clarify.clarification(_clar_plan(varies_by=[]), ev) is None                 # planner: does not vary
    assert clarify.clarification(_clar_plan(), _clar_ev([_clar_hit(1, 10, ["2024-25"]), _clar_hit(2, 10, ["2025-26"])])) is None
    table = _clar_hit(5, 20, ["2021-22", "2022-23", "2023-24", "2024-25"])                # one passage covers all years
    assert clarify.clarification(_clar_plan(), _clar_ev([table])) is None
    weak = _clar_ev([_clar_hit(1, 10, ["2024-25"], rerank=0.1), _clar_hit(2, 11, ["2025-26"], rerank=0.1)])
    assert clarify.clarification(_clar_plan(), weak) is None


def test_asks_which_department_from_retrieved_documents():
    from app.answer import clarify
    ev = _clar_ev([_clar_hit(1, 10, depts=["Computer Engineering"]), _clar_hit(2, 11, depts=["Mechanical Engineering"])])
    msg, opts = clarify.clarification(_clar_plan(varies_by=["department"]), ev)
    assert set(opts) == {"Computer Engineering", "Mechanical Engineering"} and "department" in msg


def test_planner_years_only_kept_when_user_mentions_a_year(model):
    from app.retrieval import planner
    model["plan"] = plan_json("academic calendar", [("academic calendar", [("academic calendar", "keyword")])])
    model["plan"]["entities"] = {"years": ["2026-27"]}  # the model added the current year on its own
    assert planner.build_plan("academic calendar", []).academic_years == []
    model["plan"] = plan_json("academic calendar 2024-25", [("academic calendar", [("academic calendar 2024-25", "keyword")])])
    model["plan"]["entities"] = {"years": ["2024-25"]}
    assert planner.build_plan("academic calendar 2024-25", []).academic_years == ["2024-25"]


def test_no_question_when_top_passage_is_a_year_wise_table():
    from app.answer import clarify
    table = _clar_hit(1, 10, ["2024-25"])
    table.content = "| 2024-2025 | 992 | 60.32 | 2023-2024 | 879 | 53 | 2022-2023 | 1017 | 36 |"
    ev = _clar_ev([table, _clar_hit(2, 11, ["2023-24"]), _clar_hit(3, 12, ["2022-23"])])
    assert clarify.clarification(_clar_plan(), ev) is None


def test_option_replies_continue_the_previous_question():
    from app.retrieval.query import analyze
    for reply in ["latest", "the latest one", "2025-26", "mechanical", "B.Tech"]:
        assert analyze(reply, ["academic calendar"]).is_followup, reply
    assert not analyze("latest placement news", ["academic calendar"]).is_followup
