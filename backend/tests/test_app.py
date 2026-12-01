import pytest
from fastapi.testclient import TestClient

from app import auth, config, crawler, db as dbmod, ingest, llm, pipeline, query, retrieval, taxonomy


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "LLM_PROVIDER", "mock")
    monkeypatch.setattr(config, "CRAWL_ON_EMPTY_START", False)
    monkeypatch.setattr(config, "CRAWL_INTERVAL_HOURS", 0)
    monkeypatch.setattr(pipeline, "live_refresh", lambda plan, variants: 0)
    dbmod.init_db()
    yield


def add_page(url, title, text, kind="Web page"):
    parsed = ingest.Parsed(title=title, kind=kind, pages=[(1 if kind == "PDF" else None, text)])
    return ingest.upsert_source(url, parsed, embed_now=False)


COUNCIL = ("PCCOE Academic Council academic years 2026-27, 2027-28 and 2028-29. "
           "4 HOD-Computer Prof.Dr.Mrs. S. D. Patil Member "
           "5 HOD-CSE(AI&ML) Prof.Dr.Mrs.A.D.Thakare Member "
           "8 HOD-IT Prof.Dr. J. V. Katti Member "
           "10 HOD-Mechanical Prof.Dr. P. R. Kale Member")


# ---------------------------------------------------------------- unit

def test_url_allowlist_and_scope():
    assert crawler.allowed("https://www.pccoepune.com/about")
    assert crawler.allowed("https://aiml.pccoepune.com/")
    assert not crawler.allowed("https://example.com/pccoepune.com")
    assert not crawler.allowed("https://pccoepune.com.evil.com/")
    assert not crawler.allowed("file:///etc/passwd")
    assert not crawler.allowed("https://user:pw@www.pccoepune.com/")


def test_password_hashing_and_tokens():
    saved = auth.hash_password("correct horse battery")
    assert saved.startswith("pbkdf2_sha256$600000$")
    assert auth.verify_password("correct horse battery", saved)
    assert not auth.verify_password("wrong", saved)
    token = auth.issue_token(7, "alice")
    assert auth.decode_token(token)["sub"] == "7"
    tampered = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    assert auth.decode_token(tampered) is None


def test_chunking_respects_size_and_overlap():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(30))
    chunks = ingest.chunk_text(text)
    assert len(chunks) > 3
    assert all(len(c) <= config.CHUNK_SIZE for c in chunks)


def test_html_parser_keeps_tables_and_drops_navigation():
    html = """<html><head><title>Fees</title></head><body><nav>Home About Contact</nav>
    <h2>Hostel fees</h2><table><tr><th>Category</th><th>Amount</th></tr><tr><td>Girls hostel</td><td>Rs. 95,000</td></tr></table>
    <footer>Copyright</footer></body></html>"""
    parsed = ingest.parse_html(html, "https://www.pccoepune.com/hostel.php")
    assert "Girls hostel | Rs. 95,000" in parsed.text
    assert "Home About Contact" not in parsed.text
    assert "Copyright" not in parsed.text


def test_incremental_sync_keeps_unchanged_chunks():
    url = "https://www.pccoepune.com/sync-test.php"
    body = "\n\n".join(f"Section {i}: " + "content " * 80 for i in range(5))
    assert add_page(url, "Sync test", body) == "new"
    assert add_page(url, "Sync test", body) == "unchanged"
    changed = body.replace("Section 4: ", "Section 4 updated: ")
    assert add_page(url, "Sync test", changed) == "changed"
    with dbmod.db() as c:
        n_chunks = c.execute("SELECT count(*) FROM chunks").fetchone()[0]
        n_fts = c.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
    assert n_chunks == n_fts > 0


def test_taxonomy_and_language_detection():
    assert taxonomy.find_departments("who is hod of comp dept") == ["Computer Engineering"]
    assert taxonomy.find_departments("what about IT?") == ["Information Technology"]
    assert taxonomy.find_departments("what is it") == []
    assert taxonomy.find_fee_subtypes("hostel fees for girls") == ["hostel"]
    assert taxonomy.find_academic_year("B.Tech fees 2025-26") == "2025-26"
    assert taxonomy.find_year_of_study("college se kitni door hai") is None
    assert taxonomy.detect_language("hostel ki fees kitni hai") == "hinglish"
    assert taxonomy.detect_language("वसतिगृह फी किती आहे") == "mr"


def test_clarification_and_followup():
    plan = query.understand("what are the fees", [])
    assert plan.clarification and "tuition" in plan.clarification
    plan = query.understand("who is the hod", [])
    assert plan.clarification and "department" in plan.clarification
    plan = query.understand("and mechanical?", ["who is hod of comp dept"])
    assert plan.is_followup and plan.departments == ["Mechanical Engineering"] and "hod" in plan.topics
    plan = query.understand("वसतिगृह फी किती आहे", [])
    assert "hostel" in plan.english_terms and "fees" in plan.english_terms


def test_ranker_formula_bounds():
    hit = retrieval.Hit(rowid=1, chunk_id="x", source_id=1, text="Hostel fees for girls: Rs. 95,000 per year", title="Hostel fees",
                        url="https://www.pccoepune.com/hostel.php", page=None, category="hostel", department="", year="", doc_type="Web page")
    r, cov, comp = retrieval.score_hit(hit, ["hostel", "fees", "girls"], "hostel fees girls", 0.0, 1)
    assert cov == 1.0 and comp["F"] == 1.0
    assert abs(r - (0.26 + 0.14 + 0.10 * comp["T"] + 0.10)) < 1e-3  # components are reported rounded to 3 places
    assert 0 <= r <= retrieval.LEXICAL_MAX


def test_citation_markers_are_validated_and_renumbered():
    hits = [retrieval.Hit(rowid=i, chunk_id=str(i), source_id=i, text="t", title=f"S{i}", url=f"https://www.pccoepune.com/{i}.pdf",
                          page=3, category="", department="", year="", doc_type="PDF") for i in (1, 2)]
    text, cites = pipeline.finalize_citations("Fact A [2]. Fact B [9]. Fact C [1, 2].", hits)
    assert text == "Fact A [1]. Fact B. Fact C [2][1]."
    assert cites[0]["url"].endswith("2.pdf#page=3") and len(cites) == 2


def test_hod_extraction():
    records = ingest.extract_hod_records(COUNCIL)
    assert {ingest.canonical_department(r["department"]) for r in records} >= {"Computer Engineering", "Information Technology", "Mechanical Engineering"}


# ---------------------------------------------------------------- pipeline

def test_pipeline_answers_from_sources_without_model():
    add_page("https://www.pccoepune.com/hostel.php", "Hostel facility and fees",
             "## Hostel fees 2025-26\nGirls hostel | Rs. 95,000 per year\nBoys hostel | Rs. 90,000 per year\nMess charges are separate.")
    add_page("https://www.pccoepune.com/account.php", "Tuition fees", "B.Tech tuition fee for 2025-26 is Rs. 1,85,665 as approved by FRA.")
    res = pipeline.answer("hostel fees for girls", [])
    assert res["meta"]["route"] == "rag-extractive"
    assert "95,000" in res["answer"]
    assert res["citations"][0]["url"] == "https://www.pccoepune.com/hostel.php"


def test_pipeline_abstains_when_evidence_is_missing():
    add_page("https://www.pccoepune.com/hostel.php", "Hostel", "Hostel rooms are allotted on merit. Wardens supervise the hostel.")
    res = pipeline.answer("what is the transport bus fee to nigdi route", [])
    assert res["meta"]["route"] == "abstain"


def test_pipeline_hod_route_and_followup():
    add_page("https://www.pccoepune.com/academic-council.php", "Academic Council", COUNCIL)
    res = pipeline.answer("who is hod of comp dept", [])
    assert "S. D. Patil" in res["answer"] and res["meta"]["route"] == "hod-records"
    res = pipeline.answer("what about IT?", ["who is hod of comp dept"])
    assert "Katti" in res["answer"]


def test_pipeline_uses_model_answer_and_strips_bad_citations(monkeypatch):
    add_page("https://www.pccoepune.com/hostel.php", "Hostel fees", "Girls hostel fee is Rs. 95,000 per year for 2025-26.")
    monkeypatch.setattr(config, "LLM_PROVIDER", "auto")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(query, "model_plan", lambda q, h: None)
    monkeypatch.setattr(retrieval, "dense_candidates", lambda variants: None)
    monkeypatch.setattr(llm, "generate", lambda *a, **k: "The girls hostel fee is **Rs. 95,000** per year [1]. Also [7].")
    res = pipeline.answer("girls hostel fee", [])
    assert res["meta"]["route"] == "rag-model"
    assert "[7]" not in res["answer"] and "[1]" in res["answer"]
    assert len(res["citations"]) == 1


# ---------------------------------------------------------------- API

def test_api_register_chat_history_and_privacy():
    from app.main import app

    add_page("https://www.pccoepune.com/hostel.php", "Hostel fees", "Girls hostel fee is Rs. 95,000 per year for 2025-26.")
    with TestClient(app) as alice, TestClient(app) as bob:
        assert alice.post("/api/auth/register", json={"username": "alice", "password": "alice-password"}).status_code == 200
        assert alice.post("/api/auth/register", json={"username": "alice", "password": "another-pass"}).status_code == 409
        assert bob.post("/api/auth/register", json={"username": "bob", "password": "bob-password"}).status_code == 200
        r = alice.post("/api/chat", json={"message": "girls hostel fee"})
        assert r.status_code == 200
        conv = r.json()["conversation_id"]
        assert r.json()["citations"]
        assert len(alice.get("/api/conversations").json()) == 1
        assert len(alice.get(f"/api/conversations/{conv}").json()["messages"]) == 2
        assert bob.get(f"/api/conversations/{conv}").status_code == 404
        assert bob.post("/api/chat", json={"message": "hi", "conversation_id": conv}).status_code == 404
        assert alice.delete(f"/api/conversations/{conv}").status_code == 200
        assert alice.get("/api/conversations").json() == []
        assert alice.post("/api/scraper/sync").status_code == 403
        alice.post("/api/auth/logout")
        assert alice.get("/api/conversations").status_code == 401


def test_api_login_throttling():
    from app.main import app

    with TestClient(app) as client:
        client.post("/api/auth/register", json={"username": "carol", "password": "carol-password"})
        client.post("/api/auth/logout")
        codes = [client.post("/api/auth/login", json={"username": "carol", "password": "wrong"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429


def test_api_rejects_long_messages_and_requires_auth():
    from app.main import app

    with TestClient(app) as client:
        assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
        client.post("/api/auth/register", json={"username": "dave", "password": "dave-password"})
        assert client.post("/api/chat", json={"message": "x" * 2001}).status_code == 422
        assert client.get("/api/health").json()["ok"] is True


def test_seed_export_import_excludes_accounts(tmp_path, monkeypatch):
    add_page("https://www.pccoepune.com/hostel.php", "Hostel fees", "Girls hostel fee is Rs. 95,000 per year for 2025-26.")
    auth.create_user("erin", "erin-password")
    seed = tmp_path / "seed.db"
    dbmod.export_seed(seed)
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "fresh.db")
    dbmod.init_db()
    assert dbmod.import_seed(seed) == 1
    ingest.rebuild_fts_if_inconsistent()
    with dbmod.db() as c:
        assert c.execute("SELECT count(*) FROM users").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM chunks").fetchone()[0] == c.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] > 0
    assert "95,000" in pipeline.answer("girls hostel fee", [])["answer"]
