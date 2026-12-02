"""URL handling, format detection, multi-format extraction, OCR, chunking and taxonomy (no network)."""
import io

import pymupdf
import pytest

from app.crawler import links, urls
from app.ingestion import parsers
from app.ingestion.chunking import chunk_units
from app.ingestion.types import Block, Unit
from app.knowledge import entities, taxonomy as tx


# ---------------------------------------------------------------- URLs

def test_normalisation_and_scope():
    assert urls.normalize("HTTP://WWW.PCCOEPUNE.COM/index.php?utm_source=x#top") == "https://www.pccoepune.com/"
    assert urls.normalize("../pdf/a.pdf", "https://www.pccoepune.com/x/y.php") == "https://www.pccoepune.com/pdf/a.pdf"
    assert urls.normalize("mailto:a@b.com") is None
    assert urls.allowed("https://computer.pccoepune.com/faculty")
    assert not urls.allowed("https://pccoepune.com.evil.example/")
    assert not urls.allowed("https://user:pw@www.pccoepune.com/")
    assert urls.exclusion_reason("https://www.pccoepune.com/a.mp4").startswith("non-text asset")
    assert urls.exclusion_reason("https://www.pccoepune.com/notice.pdf") is None
    assert urls.priority("https://www.pccoepune.com/fee-structure.php", 1) < urls.priority("https://www.pccoepune.com/pdf/bs/2015.pdf", 1)


def test_link_discovery_covers_js_frames_and_viewers():
    html = """<html><head><link rel="canonical" href="/about.php"></head><body>
      <a href="/a.php">A</a><a href="https://external.example/x">ext</a>
      <button onclick="window.open('/pdf/notice.pdf')">View</button>
      <iframe src="/viewer.html?file=/pdf/syllabus.pdf"></iframe>
      <div data-href="/b.php"></div><img data-src="/img/photo.jpg">
      <!-- <a href="/commented.php">x</a> --></body></html>"""
    found = dict(links.extract_links(html, "https://www.pccoepune.com/x/"))
    assert "https://www.pccoepune.com/a.php" in found
    assert "https://www.pccoepune.com/pdf/notice.pdf" in found
    assert "https://www.pccoepune.com/pdf/syllabus.pdf" in found
    assert "https://www.pccoepune.com/b.php" in found
    assert "https://www.pccoepune.com/about.php" in found
    assert not any("external.example" in u for u in found)
    assert not any("photo.jpg" in u for u in found)


def test_sitemap_parsing():
    pages, nested = links.parse_sitemap(b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://www.pccoepune.com/a.php</loc></url></urlset>')
    assert pages == ["https://www.pccoepune.com/a.php"] and nested == []


# ---------------------------------------------------------------- formats

def make_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for i, body in enumerate(pages):
        page = doc.new_page()
        if body:
            page.insert_text((72, 72), f"Section {i + 1}. Heading for page {i + 1}", fontsize=18)
            page.insert_textbox(pymupdf.Rect(72, 100, 520, 760), body, fontsize=11)
    return doc.tobytes()


def test_pdf_preserves_every_page_and_flags_blank_pages():
    data = make_pdf(["Clause 4.2 Attendance: students must have 75% attendance. " * 4, "", "Final clause 9.1 Appeals are heard by the Dean. " * 4])
    assert parsers.detect_format("https://x/y", "application/octet-stream", data) == "pdf"
    doc = parsers.parse("pdf", data, "https://www.pccoepune.com/pdf/rules.pdf")
    assert doc.expected_units == 3 and [u.number for u in doc.units] == [1, 2, 3]
    assert doc.units[1].status in ("empty", "needs_ocr")
    assert "75% attendance" in doc.units[0].text and "Appeals" in doc.units[2].text
    chunks = chunk_units(doc.units)
    assert {c.unit_number for c in chunks} == {1, 3}


def test_docx_extracts_headings_tables_and_sections():
    import docx

    d = docx.Document()
    d.add_heading("Examination Rules", 1)
    d.add_paragraph("Students must carry ID cards.")
    d.add_heading("Fees", 1)
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "Item", "Amount", "Exam fee", "1500"
    buf = io.BytesIO(); d.save(buf)
    doc = parsers.parse("docx", buf.getvalue(), "https://x/rules.docx")
    assert len(doc.units) == 2 and doc.units[1].label == "Fees"
    assert "Exam fee | 1500" in doc.text


def test_xlsx_keeps_sheets_rows_and_cell_range():
    from openpyxl import Workbook

    wb = Workbook(); ws = wb.active; ws.title = "Timetable"
    ws.append(["Date", "Subject"]); ws.append(["12-05-2026", "Machine Learning"])
    wb.create_sheet("Fees").append(["Category", "Amount"])
    buf = io.BytesIO(); wb.save(buf)
    doc = parsers.parse("xlsx", buf.getvalue(), "https://x/tt.xlsx")
    assert [u.label for u in doc.units] == ["Timetable", "Fees"]
    chunks = chunk_units(doc.units)
    tt = next(c for c in chunks if c.unit_number == 1)
    assert "Subject: Machine Learning" in tt.content and "cells A1:" in tt.content


def test_pptx_extracts_slides_tables_and_notes():
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "Placement Highlights"
    s.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table.cell(1, 0).text = "Highest package 33 LPA"
    s.notes_slide.notes_text_frame.text = "Mention recruiter list"
    buf = io.BytesIO(); prs.save(buf)
    doc = parsers.parse("pptx", buf.getvalue(), "https://x/p.pptx")
    assert doc.units[0].unit_type == "slide" and doc.units[0].label == "Placement Highlights"
    assert "33 LPA" in doc.text and "Speaker notes" in doc.text


def test_csv_txt_rtf_and_html_comments():
    assert "Fee: Hostel; Amount: 100000" in chunk_units(parsers.parse("csv", b"Fee,Amount\nHostel,100000\n", "https://x/a.csv").units)[0].content
    assert "Line" in parsers.parse("txt", b"# Title\n\nLine one", "https://x/a.txt").text
    assert "Hello RTF" in parsers.parse("rtf", rb"{\rtf1\ansi Hello RTF}", "https://x/a.rtf").text
    html = b"<html><body><nav>Home | About</nav><!-- <h2>Hidden</h2> --><h1>Fees</h1><table><tr><th>Category</th><th>Fee</th></tr><tr><td>Girls hostel</td><td>1,00,000</td></tr></table><footer>(c)</footer></body></html>"
    doc = parsers.parse("html", html, "https://www.pccoepune.com/fee.php")
    assert "Girls hostel | 1,00,000" in doc.text and "Hidden" not in doc.text and "Home | About" not in doc.text


def test_ocr_reads_rendered_text():
    from PIL import Image, ImageDraw, ImageFont

    from app.ingestion import ocr

    if not ocr.available():
        pytest.skip("OCR engine not installed")
    img = Image.new("RGB", (1400, 220), "white")
    try:
        font = ImageFont.truetype("arial.ttf", 48)
    except OSError:
        font = ImageFont.load_default(size=48)
    ImageDraw.Draw(img).text((30, 70), "Attendance requirement 75 percent", fill="black", font=font)
    buf = io.BytesIO(); img.save(buf, "PNG")
    text, conf = ocr.ocr_image(buf.getvalue())
    assert "75" in text and "Attendance" in text and conf > 0.5


# ---------------------------------------------------------------- chunking & taxonomy

def test_chunking_tables_repeat_headers_and_clauses_are_captured():
    rows = [["Category", "Fee"]] + [[f"Category {i}", f"{1000 + i}"] for i in range(200)]
    unit = Unit("page", 7, blocks=[Block("heading", "Fee Structure", level=2), Block("table", rows=rows, header=True),
                                   Block("text", "4.2.1 Students failing to pay fees by the due date shall pay a late fine.")])
    chunks = [c for c in chunk_units([unit]) if c.level == "child"]
    assert len(chunks) > 2 and all(c.unit_number == 7 for c in chunks)
    table_chunks = [c for c in chunks if "Category" in c.content and "Fee" in c.content]
    assert all(c.content.startswith("Category | Fee") for c in table_chunks)
    assert any(c.section_ref == "4.2.1" for c in chunks)
    assert all(c.heading == "Fee Structure" for c in chunks)


def test_semester_and_department_normalisation():
    for q in ["7th sem", "Semester VII", "sem 7", "seventh semester", "S7 timetable"]:
        assert tx.find_semesters(q) == [7], q
    assert tx.find_departments("hod of comp dept") == ["Computer Engineering"]
    assert tx.find_departments("what about IT?") == ["Information Technology"]
    assert tx.find_departments("what is it") == []
    assert tx.find_departments("Mechanical department") == ["Mechanical Engineering"]
    assert tx.detect_language("hostel ki fees kitni hai") == "hinglish"
    assert tx.detect_language("प्रवेश प्रक्रिया काय आहे") == "mr"
    assert "hostel" in tx.correct_typos("hostle fees")


def test_role_extraction_requires_department():
    council = "Academic Council academic years 2026-27. 4 HOD-Computer Prof.Dr.Mrs. S. D. Patil Member 9 HOD-Mechanical Prof.Dr. P. R. Kale Member"
    roles = entities.extract_roles(council, None)
    assert {(r["department"], r["person"]) for r in roles} >= {("Computer Engineering", "Prof.Dr.Mrs. S. D. Patil"), ("Mechanical Engineering", "Prof.Dr. P. R. Kale")}
    assert entities.extract_roles("Dr. A. B. Somebody, HOD", None) == []  # no department → not a verifiable HOD claim
    dept_page = entities.extract_roles("Dr. Ajay K. Gaikwad\nHead of Department", "Civil Engineering")
    assert dept_page and dept_page[0]["department"] == "Civil Engineering"


def test_invisible_characters_are_stripped():
    from app.ingestion.parsers.pdf import _clean as pdf_clean

    zw = "​"
    assert pdf_clean(f"{zw}Distributed{zw} Systems{zw}") == "Distributed Systems"
    html = f"<html><body><h2>Course:{zw} Distributed{zw} Systems</h2><p>Code:{zw} BCER27PC01</p></body></html>".encode()
    parsed = parsers.parse("html", html, "https://x/syllabus.php")
    assert zw not in parsed.text and "Distributed Systems" in parsed.text


def test_new_question_is_not_treated_as_followup():
    from app.retrieval import query as q

    hist = ["Who is the HOD of Computer Engineering?"]
    a = q.analyze("broo which companies visit this college for placements", hist)
    assert not a.is_followup and a.departments == []
    a = q.analyze("and IT?", hist)
    assert a.is_followup and a.departments == ["Information Technology"] and "hod" in a.topics
    a = q.analyze("his email?", hist)
    assert a.is_followup and a.departments == ["Computer Engineering"]


def test_wide_table_keeps_column_meaning():
    """A 2-row merged header (branch -> rounds) with many columns: every value keeps its branch, round and category."""
    branches = ["MECH", "E&TC", "Computer", "IT"]
    head1 = ["Branch", ""] + [x for b in branches for x in (b, "", "")]
    head2 = ["Category", ""] + ["Round-1", "Round-2", "Round-3"] * len(branches)
    rows = [head1, head2,
            ["OPEN", "GOPENS"] + [f"{1000 * (i + 1) + r} (9{i}.5)" for i in range(4) for r in range(3)],
            ["", "LOPENS"] + [f"{5000 + 10 * i + r} (88.1)" for i in range(4) for r in range(3)],
            ["TFWS", ""] + [f"{200 + r} (99.1)" if i == 2 else "_" for i in range(4) for r in range(3)]]
    chunks = chunk_units([Unit("page", 1, blocks=[Block("heading", "FY B.Tech Cut Off 2025-26", level=1),
                                                  Block("table", rows=rows, header=True)])])
    comp = next(c.content for c in chunks if c.level == "child" and "Computer:" in c.content.split("\n")[0])
    assert "OPEN / GOPENS — Computer — Round-1: 3000 (92.5); Round-2: 3001 (92.5)" in comp
    assert "OPEN / LOPENS — Computer — Round-1: 5020 (88.1)" in comp  # row label carried down the merged cell
    assert "TFWS — Computer — Round-1: 200 (99.1)" in comp  # a new parent label does not inherit the old sub-label
    assert "MECH" not in comp  # one piece per branch


def test_cs_abbreviation_maps_to_computer_engineering():
    assert tx.find_departments("category wise cutoff for cs") == ["Computer Engineering"]


def test_junk_document_titles_fall_back_to_file_name():
    from app.ingestion.pipeline import choose_title
    url = "https://www.pccoepune.com/pdf/cutoff/fy-b.tech-cutoff-2024-25.pdf"
    assert "cutoff" in choose_title("effdd43df39d1c38f6b206d71b704bff1bcd1a6ceda9cd3edd63c95181714a5a.xlsx", url)
    assert choose_title("Untitled", url) == choose_title("", url)
    assert choose_title("Microsoft Word - Fee Structure 2026-27.docx", url) == "Fee Structure 2026-27"
    assert choose_title("FY B.Tech Cutoff A.Y.2025-26.xlsx", url) == "FY B.Tech Cutoff A.Y.2025-26"


@pytest.mark.parametrize("question,lang", [
    ("mala fees che vicharyache hote konla contact karu?", "romanised-mr"),
    ("IT branch cha TFWS cutoff kiti hota", "romanised-mr"),
    ("hostel fee kitni hai", "hinglish"),
    ("admission process kya hai", "hinglish"),
    ("मला एम.टेक करता-करता नोकरी पण करता येईल का?", "mr"),
    ("मुझे हॉस्टल की फीस बताइए", "hi"),
    ("who is the principal", "en"),
    ("is there a hostel", "en"),
])
def test_language_detection_tells_hindi_marathi_and_english_apart(question, lang):
    assert tx.detect_language(question) == lang


def test_hinglish_function_words_are_not_search_terms():
    terms = tx.content_terms("mala fees che vicharyache hote konla contact karu?")
    assert "fees" in terms and "contact" in terms
    assert not {"mala", "che", "hote", "konla", "karu"} & set(terms)
