"""Evidence-backed entity extraction: HOD / Director / Principal roles and named programmes, notices and regulations."""
from __future__ import annotations

import re

from app.knowledge import taxonomy

NAME = r"(?:Prof\.?|Dr\.?|Mr\.?|Mrs\.?|Ms\.?)(?:\s*(?:\(?Dr\.?\)?|Mrs\.?|Prof\.?))*\s*[A-Z][A-Za-z.'\-]*(?:\s+[A-Z][A-Za-z.'\-]*){0,4}"
HOD_LABEL = r"(?:HOD|H\.O\.D\.?|Head\s+of\s+(?:the\s+)?Department|Department\s+Head|Head\s*,?\s*Department\s+of\s+[A-Za-z&\s()]{3,60})"

# "4 HOD-Computer Prof.Dr.Mrs. S. D. Patil Member" (Academic Council style lists)
COUNCIL_ROW = re.compile(r"\b\d+[\s|]+HOD\s*[-–]\s*(?P<dept>[^\n|]{2,70}?)[\s|]+(?P<name>(?:Prof|Professor|Dr|Mrs|Mr|Ms)\.?[^\n|]{2,70}?)[\s|]+(?:Member|Chairman|Secretary|Invitee)\b")
NAME_THEN_ROLE = re.compile(rf"(?P<name>{NAME})\s*[,\n|:(\-–]+\s*(?:Professor\s*(?:and|&)\s*|Associate Professor\s*(?:and|&)\s*)?(?P<role>{HOD_LABEL})", re.M)
ROLE_THEN_NAME = re.compile(rf"(?P<role>{HOD_LABEL})\s*(?:[:\-–|\n]|is)\s*(?P<name>{NAME})", re.M)
DIRECTOR = re.compile(rf"(?P<name>{NAME})\s*[,\n|:(\-–]+\s*(?P<role>Director|Principal|Dean\s+[A-Z][A-Za-z&\s]{{2,30}}?)\b", re.M)
ACADEMIC_PERIOD = re.compile(r"academic years?\s+([0-9\-–, and]{7,60})", re.I)


EXTERNAL = re.compile(r"\b(PICT|COEP|VIT|MIT|AIT|Army Institute|Indira|Sinhgad|D\.?\s?Y\.?\s?Patil|Bharati|Symbiosis|IIT|NIT|"
                      r"College|University|Institute of Technology|Ltd|Pvt|Industries|Technologies|Solutions)\b", re.I)


def _clean_name(n: str) -> str:
    n = re.sub(r"\s+", " ", n).strip(" ,.-–|:")
    n = re.sub(r"\b(Member|Chairman|Secretary|Professor|Associate|Assistant|Head|HOD|Department|Designation|Qualification|Sir|Madam)\b.*$",
               "", n).strip(" ,.-–")
    return n


def person_key(name: str) -> str:
    """Surname + first initial, so 'Prof.Dr.Mrs. S. D. Patil' and 'Dr. Sonali D. Patil' compare equal."""
    n = re.sub(r"\b(Prof|Professor|Dr|Mrs|Mr|Ms|Sir|Madam)\b\.?", " ", name, flags=re.I)
    parts = [p for p in re.split(r"[\s.]+", n) if p]
    return f"{parts[-1].lower()}_{parts[0][0].lower()}" if parts else name.lower()


def _is_external(context_after: str) -> bool:
    """A role followed by another institution (e.g. Board of Studies members from other colleges)."""
    window = context_after[:120]
    if re.search(r"PCCO?E|Pimpri Chinchwad", window, re.I):
        return False
    return bool(EXTERNAL.search(window))


def extract_roles(text: str, doc_department: str | None) -> list[dict]:
    """Return [{department, person, role, evidence, period}] — only what the text states explicitly."""
    out: list[dict] = []
    flat = re.sub(r"[ \t]+", " ", text)
    period_m = ACADEMIC_PERIOD.search(flat)
    period = period_m.group(1).strip() if period_m else None

    for m in COUNCIL_ROW.finditer(re.sub(r"\s+", " ", flat)):
        dept_label = m.group("dept").strip(" -–:()")
        found = taxonomy.find_departments(dept_label)
        out.append({"department": canonical_department(dept_label, found), "label": dept_label, "person": _clean_name(m.group("name")),
                    "role": "HOD", "evidence": m.group(0)[:400], "period": period})
    for rx in (NAME_THEN_ROLE, ROLE_THEN_NAME):
        for m in rx.finditer(flat):
            role_text = m.group("role")
            label_dept = taxonomy.find_departments(role_text)
            dept = label_dept[0] if label_dept else doc_department
            if not dept:
                continue  # an HOD claim without a department cannot be verified
            name = _clean_name(m.group("name"))
            if len(name) < 6 or _is_external(flat[m.end(): m.end() + 160]):
                continue
            out.append({"department": dept, "label": dept, "person": name, "role": "HOD",
                        "evidence": flat[max(0, m.start() - 80): m.end() + 80].strip()[:400], "period": period})
    for m in DIRECTOR.finditer(flat):
        name = _clean_name(m.group("name"))
        role = re.sub(r"\s+", " ", m.group("role")).strip()
        if len(name) >= 6:
            out.append({"department": None, "label": "Institute", "person": name, "role": role,
                        "evidence": flat[max(0, m.start() - 60): m.end() + 60].strip()[:400], "period": period})
    uniq, seen = [], set()
    for r in out:
        key = (r["department"], r["role"].lower(), r["person"].lower())
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    return uniq


def canonical_department(label: str, found: list[str] | None = None) -> str:
    v = taxonomy.norm(label)
    if "regional" in v and "computer" in v:
        return "Computer Engineering (Regional Language)"
    if "regional" in v and "civil" in v:
        return "Civil Engineering (Regional Language)"
    if "vlsi" in v or re.fullmatch(r"ee.*", v):
        return "Electronics Engineering (VLSI Design & Technology)"
    if re.search(r"\bas\s*&\s*h\b|\bash\b", v):
        return "Applied Sciences & Humanities (First Year)"
    if v.strip() == "it":
        return "Information Technology"
    if re.search(r"\be\s*&\s*tc\b|\bentc\b", v):
        return "Electronics & Telecommunication Engineering"
    if v.strip() == "mds":
        return "Artificial Intelligence & Data Science"
    if v.strip() == "mca":
        return "Master of Computer Applications (MCA)"
    found = found if found is not None else taxonomy.find_departments(label)
    return found[0] if found else label.strip()
