"""Database-backed tests: indexing, incremental updates, FTS, pgvector, hybrid + entity-aware retrieval, deep PDF pages,
citations, answer service, Redis cache + fallback, jobs and the HTTP API."""
import uuid
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.answer import citations as cit
from app.answer import service
from app.cache.redis_cache import cache
from app.db.models import Chunk, Document, Embedding, Source
from app.db.session import session_scope
from app.ingestion import pipeline
from app.ingestion.types import Block, ParsedDocument, Unit
from app.jobs import queue
from app.providers import llm
from app.retrieval import query as qmod
from app.retrieval import search


def ingest(url: str, title: str, units: list[Unit], fmt: str = "html") -> int:
    with session_scope() as s:
        src = s.scalar(select(Source).where(Source.url == url))
        if src is None:
            src = Source(url=url, domain=url.split("/")[2], status="parsed")
            s.add(src)
            s.flush()
        parsed = ParsedDocument(title=title, file_format=fmt, units=units, expected_units=len(units), extraction_method="test")
        data = (title + "".join(u.text for u in units)).encode()
        doc = pipeline.upsert_document(s, src, parsed, data=data, fmt=fmt, storage_path=None, rendered_path=None)
        doc_id = doc.id
    pipeline.finalize_document(doc_id)
    return doc_id


def page(n: int, *texts: str, heading: str = "") -> Unit:
    blocks = ([Block("heading", heading, level=2)] if heading else []) + [Block("text", t) for t in texts]
    return Unit("page", n, blocks=blocks)


@pytest.fixture()
def corpus(clean_db):
    ingest("https://mechanical.pccoepune.com/about.php", "Mechanical Engineering Department",
           [Unit("section", 1, blocks=[Block("text", "The Mechanical Engineering department has CAD/CAM and thermal engineering laboratories.")])])
    ingest("https://computer.pccoepune.com/about.php", "Computer Engineering Department",
           [Unit("section", 1, blocks=[Block("text", "The Computer Engineering department has AI and cloud computing laboratories.")])])
    pages = [page(i, f"General academic regulation text number {i} covering conduct and evaluation norms.") for i in range(1, 41)]
    pages[0] = page(1, "Clause 1.1 These regulations apply to all B.Tech programmes from academic year 2025-26.", heading="Preamble")
    pages[19] = page(20, "Clause 6.3 A student must maintain a minimum of 75 percent attendance in each course to be eligible for the end semester examination.", heading="Attendance")
    pages[39] = page(40, "Clause 14.2 Grievances about results may be appealed to the Controller of Examinations within 15 days.", heading="Appeals")
    ingest("https://www.pccoepune.com/pdf/academic-regulations-2025.pdf", "Academic Regulations 2025", pages, fmt="pdf")
    ingest("https://www.pccoepune.com/fee-structure.php", "Fee Structure",
           [Unit("section", 1, blocks=[Block("heading", "Hostel and Mess Fee For AY 2026-27", level=2),
                                       Block("table", rows=[["Category", "Hostel Fee", "Mess Fee"], ["Hostel Girls (New)", "1,00,000/-", "55,000/-"]], header=True)])])
    ingest("https://www.pccoepune.com/academic-council.php", "Academic Council",
           [Unit("section", 1, blocks=[Block("text", "Academic Council academic years 2026-27. 4 HOD-Computer Prof.Dr.Mrs. S. D. Patil Member 9 HOD-Mechanical Prof.Dr. P. R. Kale Member")])])
    yield


# ---------------------------------------------------------------- indexing

def test_chunks_fts_and_vectors_are_consistent(corpus):
    with session_scope() as s:
        children = s.scalar(text("SELECT count(*) FROM chunks WHERE level='child'"))
        vectors = s.scalar(text("SELECT count(*) FROM embeddings"))
        pages = s.scalar(text("SELECT count(*) FROM document_units u JOIN documents d ON d.id=u.document_id WHERE d.file_format='pdf'"))
    assert children == vectors > 0
    assert pages == 40


def test_incremental_update_keeps_unchanged_embeddings(corpus):
    url = "https://www.pccoepune.com/fee-structure.php"
    with session_scope() as s:
        doc_id = s.scalar(select(Document.id).join(Source).where(Source.url == url))
        before = {r.content_hash: r.id for r in s.scalars(select(Chunk).where(Chunk.document_id == doc_id))}
    v0 = cache.kb_version()
    ingest(url, "Fee Structure", [Unit("section", 1, blocks=[
        Block("heading", "Hostel and Mess Fee For AY 2026-27", level=2),
        Block("table", rows=[["Category", "Hostel Fee", "Mess Fee"], ["Hostel Girls (New)", "1,00,000/-", "55,000/-"]], header=True),
        Block("text", "Contact Details: Girls Hostel 020 - 2760 0146")])])
    with session_scope() as s:
        after = {r.content_hash: r.id for r in s.scalars(select(Chunk).where(Chunk.document_id == doc_id))}
        kept = set(before) & set(after)
        assert kept and all(before[h] == after[h] for h in kept)  # same rows → embeddings preserved
        assert s.scalar(select(text("count(*)")).select_from(Embedding).where(Embedding.chunk_id.in_([after[h] for h in kept]))) == len(kept)
    assert cache.kb_version() > v0


# ---------------------------------------------------------------- retrieval

def retrieve(q: str, history=None):
    a = qmod.analyze(q, history or [])
    return a, search.retrieve(a, qmod.search_queries(a))


@pytest.mark.parametrize("q,page_no", [("which programmes do these regulations apply to", 1),
                                       ("minimum attendance percentage to be eligible for end semester examination", 20),
                                       ("how to appeal grievances about results to Controller of Examinations", 40)])
def test_deep_pdf_retrieval_beginning_middle_end(corpus, q, page_no):
    _, r = retrieve(q)
    assert r.confident
    top = r.hits[0]
    assert top.title == "Academic Regulations 2025" and top.unit_number == page_no


def test_entity_aware_filtering_never_returns_other_department(corpus):
    a, r = retrieve("Tell me about the Mechanical Engineering department laboratories")
    assert a.departments == ["Mechanical Engineering"]
    assert r.hits and all("Computer Engineering" not in h.departments or "Mechanical Engineering" in h.departments for h in r.hits)
    assert r.hits[0].url.startswith("https://mechanical.")


def test_fts_and_vector_candidates_both_contribute(corpus):
    a = qmod.analyze("hostel fees for girls", [])
    with session_scope() as s:
        assert search.fts(s, "hostel fees girls", a, 10)
        assert search.vector(s, "how much does the girls hostel cost", a, 10)


def test_table_chunks_preserve_headers_and_followup_plan(corpus):
    ingest("https://www.pccoepune.com/pdf/intake-matrix.pdf", "Programme-wise Seat Matrix 2026-27",
           [page(1, "The published seat matrix.", heading="Sanctioned intake"),
            Unit("page", 2, blocks=[
                Block("heading", "Branch-wise sanctioned intake", level=2),
                Block("table", rows=[
                    ["Programme", "Branch", "Sanctioned Intake", "CAP Seats", "Institute Level Seats"],
                    ["B.Tech", "Computer Engineering", "120", "108", "12"],
                    ["B.Tech", "Information Technology", "60", "54", "6"],
                ], header=True),
            ])], fmt="pdf")
    plan = __import__("app.retrieval.planner", fromlist=["build_plan"]).build_plan(
        "OBC students seats for engineering B.Tech branch wise", []
    )
    assert plan.output_format == "table" and plan.requires_table
    assert plan.original == "OBC students seats for engineering B.Tech branch wise"
    with session_scope() as s:
        row = s.execute(text(
            "SELECT meta FROM chunks c JOIN documents d ON d.id=c.document_id "
            "WHERE d.title='Programme-wise Seat Matrix 2026-27' AND c.meta->>'table'='true' LIMIT 1"
        )).first()
    assert row and "Sanctioned Intake" in row.meta["table_headers"]


def test_s3_storage_round_trip_uses_configured_prefix(monkeypatch, tmp_path):
    class FakeObjectStorage:
        objects = {}

        def put_object(self, *, Bucket, Key, Body):
            self.objects[(Bucket, Key)] = Body

        def get_object(self, *, Bucket, Key):
            return {"Body": BytesIO(self.objects[(Bucket, Key)])}

    client = FakeObjectStorage()
    monkeypatch.setattr(pipeline, "_object_storage_client", lambda: client)
    monkeypatch.setattr(pipeline.settings, "storage_backend", "s3")
    monkeypatch.setattr(pipeline.settings, "s3_bucket", "test-bucket")
    monkeypatch.setattr(pipeline.settings, "s3_prefix", "test-prefix")
    monkeypatch.setattr(pipeline.settings, "storage_dir", tmp_path)
    source = Source(id=42, domain="www.pccoepune.com")

    stored_path = pipeline.store_file(source, b"durable original", "pdf")

    assert stored_path == "www.pccoepune.com/42/original.pdf"
    assert client.objects[("test-bucket", "test-prefix/www.pccoepune.com/42/original.pdf")] == b"durable original"
    assert pipeline.read_file(stored_path) == b"durable original"
    assert not list(tmp_path.rglob("*"))


# ---------------------------------------------------------------- answers & citations

def test_citation_validation_flags_unsupported_numbers(corpus):
    _, r = retrieve("girls hostel fee")
    text_, cites, report = cit.validate("Girls hostel fee is 1,00,000 [1]. Mess fee is 99,999 [1]. Bogus [9].", r.hits)
    assert len(cites) == 1 and report["invalid_markers"] == 1 and report["unsupported_numbers"] == 1
    assert "not verified" in text_ and "[9]" not in text_


def test_answer_pipeline_without_model(corpus):
    """No LLM configured: deterministic query generation, role records as evidence, cited extractive answers."""
    assert service.answer("hi")["meta"]["route"] == "small-talk"
    res = service.answer("Who is the HOD of Mechanical Engineering?")
    lines = res["answer"].splitlines()
    assert res["meta"]["route"] == "rag-extractive" and "P. R. Kale" in lines[2]  # the official role record is quoted first
    assert res["trace"]["plan"]["source"] == "fallback" and res["trace"]["plan"]["subquestions"][0]["queries"]
    follow = service.answer("and computer?", ["Who is the HOD of Mechanical Engineering?"])
    assert "Patil" in follow["answer"]
    res = service.answer("What is the minimum attendance requirement?")
    assert res["citations"][0]["page"] == 20 and res["citations"][0]["url"].endswith("#page=20")


def test_abstains_and_explains_when_not_indexed(corpus):
    res = service.answer("What is the bus route to Nigdi for transport facility?")
    assert res["meta"]["route"] == "abstain" and res["meta"]["missing"] in ("not_discovered", "not_retrieved")


# ---------------------------------------------------------------- cache

def test_redis_cache_and_fallback(clean_db, monkeypatch):
    assert cache.health()["ok"]
    cache.set_json("t", "k", {"a": 1}, 60)
    assert cache.get_json("t", "k") == {"a": 1}
    # simulate Redis outage: calls degrade to no-ops, no exception
    monkeypatch.setattr(cache, "_client", None)
    monkeypatch.setattr(cache, "_down_until", 10**12)
    assert cache.get_json("t", "k") is None
    cache.set_json("t", "k2", {"b": 2}, 60)


# ---------------------------------------------------------------- jobs

def test_job_queue_dedupes_and_controls(clean_db):
    jid, created = queue.enqueue("crawl", {"max_pages": 1})
    assert created and queue.enqueue("crawl")[1] is False
    assert queue.request(jid, "pause") == "paused"
    assert queue.request(jid, "resume") == "queued"
    job = queue.claim("crawl")
    assert job.id == jid and queue.control_state(jid) == "running"
    assert queue.request(jid, "cancel") == "cancelling"


# ---------------------------------------------------------------- HTTP API

def test_api_auth_chat_privacy_and_admin(corpus):
    from app.main import app

    with TestClient(app) as alice, TestClient(app) as bob, TestClient(app) as admin:
        assert alice.get("/api/health").json()["ok"] is True
        assert alice.post("/api/chat", json={"message": "hi"}).status_code == 401
        assert alice.post("/api/auth/register", json={"username": "alice", "password": "alice-password"}).status_code == 200
        assert alice.post("/api/auth/register", json={"username": "ALICE", "password": "alice-password"}).status_code == 409
        assert bob.post("/api/auth/register", json={"username": "bob", "password": "bob-password"}).status_code == 200
        r = alice.post("/api/chat", json={"message": "What is the minimum attendance requirement?"})
        assert r.status_code == 200 and r.json()["citations"]
        cid = r.json()["conversation_id"]
        assert len(alice.get(f"/api/conversations/{cid}").json()["messages"]) == 2
        assert bob.get(f"/api/conversations/{cid}").status_code == 404
        assert bob.post("/api/chat", json={"message": "hi", "conversation_id": cid}).status_code == 404
        assert alice.post("/api/chat", json={"message": "x" * 2001}).status_code == 422
        assert alice.get("/api/admin/overview").status_code == 403
        assert admin.post("/api/auth/register", json={"username": "admin", "password": "admin-password"}).status_code == 200
        ov = admin.get("/api/admin/overview").json()
        assert ov["indexing"]["eligible"] > 0 and ov["retrieval"]["total"] >= 1
        assert admin.post("/api/admin/jobs", json={"job_type": "embed", "params": {}}).status_code == 200
        assert admin.post("/api/admin/jobs", json={"job_type": "rm -rf", "params": {}}).status_code == 422
        assert alice.delete(f"/api/conversations/{cid}").status_code == 200
        alice.post("/api/auth/logout")
        assert alice.get("/api/conversations").status_code == 401


def test_login_throttling(clean_db):
    from app.main import app

    with TestClient(app) as c:
        c.post("/api/auth/register", json={"username": "carol", "password": "carol-password"})
        codes = [c.post("/api/auth/login", json={"username": "carol", "password": "wrong"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429


def test_reprocess_keeps_ocr_text_for_unchanged_files(clean_db):
    from app.db.models import DocumentUnit

    url = "https://www.pccoepune.com/pdf/scanned-notice.pdf"
    scanned = [Unit("page", 1, status="needs_ocr", method="empty")]

    def upsert(data: bytes):
        with session_scope() as s:
            src = s.scalar(select(Source).where(Source.url == url))
            if src is None:
                src = Source(url=url, domain="www.pccoepune.com", status="parsed")
                s.add(src)
                s.flush()
            parsed = ParsedDocument(title="Scanned notice", file_format="pdf", units=[Unit("page", 1, status="needs_ocr", method="empty")],
                                    expected_units=1, extraction_method="test")
            return pipeline.upsert_document(s, src, parsed, data=data, fmt="pdf", storage_path=None, rendered_path=None).id

    doc_id = upsert(b"%PDF-original-bytes")
    with session_scope() as s:  # simulate the OCR job's result
        u = s.scalar(select(DocumentUnit).where(DocumentUnit.document_id == doc_id))
        u.text, u.status, u.extraction_method, u.blocks = "Semester VII exams begin 12 May", "extracted", "ocr", [{"kind": "text", "text": "Semester VII exams begin 12 May"}]
    upsert(b"%PDF-original-bytes")  # reprocess with identical bytes
    with session_scope() as s:
        u = s.scalar(select(DocumentUnit).where(DocumentUnit.document_id == doc_id))
        assert u.status == "extracted" and "Semester VII" in u.text
    upsert(b"%PDF-changed-bytes")  # the file changed: the page must be OCR'd again
    with session_scope() as s:
        assert s.scalar(select(DocumentUnit.status).where(DocumentUnit.document_id == doc_id)) == "needs_ocr"
    assert scanned
