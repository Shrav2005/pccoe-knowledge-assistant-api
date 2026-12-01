"""Rule-based taxonomy shared by ingestion (metadata inference) and query understanding.

The aliases are written for the example deployment (PCCOE) and must be adapted for another institution.
"""
from __future__ import annotations

import re

# Canonical department -> regex alias patterns (applied to casefolded, punctuation-normalised text).
DEPARTMENTS: dict[str, list[str]] = {
    "Computer Engineering (Regional Language)": [r"computer engineering \(?regional", r"comp(uter)? regional", r"regional language computer"],
    "Computer Science & Engineering (AI & ML)": [r"\bcse\s*\(?\s*ai\s*&?\s*(and\s*)?ml\)?", r"\bai\s*&?\s*(and\s*)?ml\b", r"\baiml\b", r"artificial intelligence (and|&) machine learning"],
    "Artificial Intelligence & Data Science": [r"\bai\s*&?\s*(and\s*)?ds\b", r"\baids\b", r"artificial intelligence (and|&) data science", r"\bdata science\b"],
    "Information Technology": [r"\binformation technology\b", r"\bit (dept|department|branch|engineering|hod|faculty|syllabus|placements?|fees?|students?)\b", r"\b(dept|department|branch|hod|head) of it\b", r"\bin it (dept|department|branch)\b", r"^it$"],
    "Electronics & Telecommunication": [r"\be\s*&\s*tc\b", r"\bentc\b", r"\bextc\b", r"electronics (and|&) tele ?communication"],
    "Electronics Engineering (VLSI Design & Technology)": [r"\bvlsi\b", r"electronics engineering"],
    "Mechanical Engineering": [r"\bmech(anical)?\b"],
    "Civil Engineering": [r"\bcivil\b"],
    "Computer Engineering": [r"\bcomp(uter)?( engg| engineering| dept| department| branch)?\b", r"\bcomps?\b", r"\bce\b"],
    "Applied Sciences & Humanities": [r"\bas\s*&\s*h\b", r"applied sciences?", r"\bfirst year (engineering|dept|department)\b", r"\bfe department\b"],
    "MCA": [r"\bmca\b"],
    "MBA": [r"\bmba\b"],
    "B.Voc": [r"\bb\.?\s?voc\b"],
}

TOPICS: dict[str, list[str]] = {
    "fees": [r"\bfees?\b", r"\btuition\b", r"\bfra\b", r"fee structure", r"\bcharges?\b", r"\bpayment\b", r"फी", r"शुल्क", r"फीस"],
    "hostel": [r"\bhostels?\b", r"\bmess\b", r"\baccommodation\b", r"छात्रावास", r"वसतिगृह", r"होस्टेल"],
    "placements": [r"\bplacements?\b", r"\bplaced\b", r"\brecruit", r"\bpackage\b", r"\bctc\b", r"\blpa\b", r"\bcompan(y|ies)\b", r"\bt\s*&\s*p\b", r"\btraining and placement\b", r"प्लेसमेंट"],
    "syllabus": [r"\bsyllabus\b", r"\bcurriculum\b", r"\bcourse structure\b", r"\bsubjects?\b", r"\bscheme\b", r"पाठ्यक्रम", r"अभ्यासक्रम"],
    "hod": [r"\bhods?\b", r"\bhead of (the )?(dept|department)\b", r"\bhead of\b", r"विभाग ?प्रमुख", r"विभागाध्यक्ष"],
    "faculty": [r"\bfaculty\b", r"\bprofessors?\b", r"\bteachers?\b", r"\bstaff\b", r"\bdean\b", r"\bprincipal\b", r"\bdirector\b", r"शिक्षक", r"प्राध्यापक"],
    "admissions": [r"\badmissions?\b", r"\bcap round\b", r"\beligibility\b", r"\bintake\b", r"\bseats?\b", r"\bcutoff\b", r"\bcut off\b", r"\bdocuments required\b", r"प्रवेश"],
    "exams": [r"\bexams?\b", r"\bexamination\b", r"\bresults?\b", r"\bgrading\b", r"\bcgpa\b", r"\bsgpa\b", r"\bbacklog\b", r"\bkt\b", r"\breval", r"परीक्षा"],
    "calendar": [r"\bacademic calendar\b", r"\bcalendar\b", r"\bschedule\b", r"\btime ?table\b", r"\bholidays?\b", r"\bsemester (start|begin|end)", r"वेळापत्रक", r"समय सारणी"],
    "notices": [r"\bnotices?\b", r"\bcirculars?\b", r"\bannouncements?\b", r"\bnews\b", r"\bevents?\b", r"\blatest\b", r"सूचना"],
    "clubs": [r"\bclubs?\b", r"\bchapters?\b", r"\bfest\b", r"\bsociet(y|ies)\b", r"\bextracurricular\b", r"\bcultural\b", r"\bsports?\b", r"क्लब"],
    "scholarship": [r"\bscholarships?\b", r"\bfreeship\b", r"\bebc\b", r"\bmahadbt\b", r"\bfinancial aid\b", r"शिष्यवृत्ती", r"छात्रवृत्ति"],
    "contact": [r"\bcontact\b", r"\bphone\b", r"\bemail\b", r"\be-mail\b", r"\baddress\b", r"\blocation\b", r"\bmobile\b", r"संपर्क"],
    "transport": [r"\btransport\b", r"\bbus(es)?\b", r"\bshuttle\b", r"\bhow to reach\b"],
    "rules": [r"\brules?\b", r"\bregulations?\b", r"\bpolic(y|ies)\b", r"\battendance\b", r"\bdress code\b", r"\banti[- ]?ragging\b", r"\bcode of conduct\b", r"नियम"],
    "accreditation": [r"\bnaac\b", r"\bnba\b", r"\bnirf\b", r"\branking\b", r"\baccredit", r"\bautonomous\b", r"\baicte\b", r"\bapproval\b"],
    "facilities": [r"\blibrary\b", r"\blabs?\b", r"\blaborator", r"\bcanteen\b", r"\bgym\b", r"\bwifi\b", r"\bfacilit", r"\bcampus\b", r"\binfrastructure\b"],
    "research": [r"\bresearch\b", r"\bpublications?\b", r"\bpatents?\b", r"\bphd\b", r"\bfunded projects?\b"],
    "grievance": [r"\bgrievance\b", r"\bcomplaint\b", r"\bombudsman\b", r"\bescalat", r"\binternal complaint\b", r"\bicc\b"],
    "programs": [r"\bprogram(me)?s?\b", r"\bcourses? offered\b", r"\bbranches\b", r"\bb\.?tech\b", r"\bm\.?tech\b", r"\bdegrees?\b"],
    "parents": [r"\bparents?\b", r"\bguardians?\b", r"पालक", r"अभिभावक"],
    "international": [r"\binternational\b", r"\bforeign\b", r"\bnri\b", r"\bexchange program", r"\bglobal\b"],
}

# Category inference for indexed sources: URL/title keyword -> category.
SOURCE_CATEGORY_RULES: list[tuple[str, str]] = [
    (r"fra|fee|fees|tuition", "fees"),
    (r"hostel|mess", "hostel"),
    (r"placement|recruit|training-and-placement|tpo|t&p", "placements"),
    (r"syllabus|curriculum|scheme|course-structure", "syllabus"),
    (r"academic-council|hod|faculty|staff|organization-chart|deandesk|director", "faculty"),
    (r"admission|cap|eligib|intake", "admissions"),
    (r"exam|result|grading|evaluation", "exams"),
    (r"calendar|timetable|time-table|schedule", "calendar"),
    (r"notice|circular|news|event|announcement", "notices"),
    (r"club|chapter|fest|swartarang|cultural|sport", "clubs"),
    (r"scholar|freeship|welfare", "scholarship"),
    (r"contact", "contact"),
    (r"transport|bus", "transport"),
    (r"rule|regulation|policy|policies|ragging|conduct|discrimination", "rules"),
    (r"naac|nba|nirf|approval|aicte|accredit|iqac|quality", "accreditation"),
    (r"facilit|library|lab", "facilities"),
    (r"research|patent|publication|phd", "research"),
    (r"grievance|complaint|icc|ombudsman", "grievance"),
    (r"international|ir-home|/ir/", "international"),
    (r"balance|account|audit|financ", "finance"),
]

FEE_SUBTYPES: dict[str, list[str]] = {
    "tuition": [r"\btuition\b", r"\bcollege fees?\b", r"\bacademic fees?\b", r"\bfra\b", r"\bcourse fees?\b", r"\bbtech fees?\b", r"\bb\.?e\.? fees?\b", r"\bannual fees?\b"],
    "hostel": [r"\bhostel\b", r"छात्रावास", r"वसतिगृह"],
    "mess": [r"\bmess\b", r"\bfood\b"],
    "admission": [r"\badmission fees?\b", r"\bregistration fees?\b", r"\bprocessing fees?\b"],
    "examination": [r"\bexam(ination)? fees?\b", r"\breval\w* fees?\b"],
    "transport": [r"\btransport\b", r"\bbus fees?\b"],
    "deposit": [r"\bdeposit\b", r"\bcaution money\b", r"\brefundable\b"],
}

PROGRAM_PATTERNS = {
    "B.Tech": r"\bb\.?\s?tech\b|\bbachelor|\bug\b|\bengineering fees\b|(?-i:\bB\.?E\.?\b)",
    "M.Tech": r"\bm\.?\s?tech\b|\bpg\b|(?-i:\bM\.?E\.?\b)",
    "MBA": r"\bmba\b",
    "MCA": r"\bmca\b",
    "PhD": r"\bph\.?\s?d\b",
}

YEAR_OF_STUDY = {  # upper-case abbreviations are matched case-sensitively ("se" is Hindi for "from")
    "FE": r"(?-i:\bF\.?E\.?\b)|\bfy\b|\bfirst year\b|\b1st year\b|\bfe (students?|syllabus|fees?)\b",
    "SE": r"(?-i:\bS\.?E\.?\b)|\bsy\b|\bsecond year\b|\b2nd year\b",
    "TE": r"(?-i:\bT\.?E\.?\b)|\bty\b|\bthird year\b|\b3rd year\b",
    "BE": r"(?-i:\bB\.?E\.? year\b)|\bfinal year\b|\bfourth year\b|\b4th year\b|\bbe (students?|syllabus|projects?)\b",
}

ACADEMIC_YEAR_RE = re.compile(r"\b(20\d{2})\s*[-–/]\s*(20)?(\d{2})\b")

# Hindi / Marathi (Devanagari and Romanised) -> English retrieval terms.
MULTILINGUAL_TERMS: dict[str, str] = {
    # Devanagari
    "फी": "fees", "फीस": "fees", "शुल्क": "fees", "छात्रावास": "hostel", "वसतिगृह": "hostel", "होस्टेल": "hostel",
    "प्लेसमेंट": "placement", "पाठ्यक्रम": "syllabus", "अभ्यासक्रम": "syllabus", "प्रवेश": "admission",
    "परीक्षा": "examination", "परिक्षा": "examination", "निकाल": "result", "परिणाम": "result", "सूचना": "notice",
    "शिष्यवृत्ती": "scholarship", "छात्रवृत्ति": "scholarship", "संपर्क": "contact", "पत्ता": "address", "पता": "address",
    "विभागप्रमुख": "hod", "विभाग": "department", "प्रमुख": "head", "विभागाध्यक्ष": "hod", "शिक्षक": "faculty",
    "प्राध्यापक": "professor", "वेळापत्रक": "timetable", "समय": "time", "सारणी": "table", "नियम": "rules",
    "पालक": "parents", "अभिभावक": "parents", "क्लब": "clubs", "बस": "bus", "वाहतूक": "transport", "परिवहन": "transport",
    "ग्रंथालय": "library", "पुस्तकालय": "library", "कॅन्टीन": "canteen", "कैंटीन": "canteen", "कॉलेज": "college",
    "महाविद्यालय": "college", "संगणक": "computer", "कंप्यूटर": "computer", "कॉम्प्युटर": "computer", "यांत्रिकी": "mechanical",
    "मेकॅनिकल": "mechanical", "मैकेनिकल": "mechanical", "सिव्हिल": "civil", "सिविल": "civil", "प्रवेशप्रक्रिया": "admission process",
    "तक्रार": "grievance", "शिकायत": "grievance", "उपस्थिती": "attendance", "उपस्थिति": "attendance", "कॅलेंडर": "calendar",
    "कैलेंडर": "calendar", "दिनदर्शिका": "calendar", "पात्रता": "eligibility", "जागा": "seats", "सीटें": "seats",
    "प्लेसमेंट्स": "placements", "कंपन्या": "companies", "कंपनियां": "companies", "पगार": "salary", "वेतन": "salary",
    "मुलींचे": "girls", "लड़कियों": "girls", "मुलांचे": "boys", "लड़कों": "boys", "मेस": "mess", "भोजन": "mess", "जेवण": "mess",
    "आंतरराष्ट्रीय": "international", "अंतरराष्ट्रीय": "international", "संशोधन": "research", "शोध": "research",
    # Romanised Hindi / Marathi
    "fi": "fees", "fis": "fees", "shulk": "fees", "hostal": "hostel", "chhatravas": "hostel", "vasatigruh": "hostel",
    "pathyakram": "syllabus", "abhyaskram": "syllabus", "pravesh": "admission", "pariksha": "examination", "nikal": "result",
    "parinam": "result", "suchna": "notice", "soochna": "notice", "shishyavrutti": "scholarship", "chhatravritti": "scholarship",
    "sampark": "contact", "patta": "address", "pata": "address", "vibhag": "department", "pramukh": "head",
    "shikshak": "faculty", "velapatrak": "timetable", "niyam": "rules", "palak": "parents", "abhibhavak": "parents",
    "granthalay": "library", "pustakalay": "library", "takrar": "grievance", "shikayat": "grievance", "upasthiti": "attendance",
    "patrata": "eligibility", "jaga": "seats", "pagar": "salary", "vetan": "salary", "mulinche": "girls", "ladkiyon": "girls",
    "ladkiyo": "girls", "mulanche": "boys", "ladko": "boys", "jevan": "mess", "khana": "mess", "bhojan": "mess",
    "college": "college", "kolej": "college", "konsa": "which", "kaunsa": "which",
}

# Function words in English, Hindi and Marathi that carry no retrieval signal.
STOPWORDS = set("""
a an and are as at be been bro bhai can could do does did for from get got had has have hey hi hello how i if in into is it its
me my of on or our please pls plz sir maam madam tell that the their them there these this those to u ur was we were what
whats when where which who whom whose why will with would you your about any anyone give know need want show find list
also some something regarding related info information details detail kindly okay ok yes no college pccoe pune
kya hai hain kitni kitna kitne kaun kon kab kahan kaha kaise ka ki ke ko se me mein mai main hum tum aap batao bata bataiye
chahiye milega milegi wala wali wale ye yeh vo woh aur bhi ho hota hoti kar karna karo please sab
kay aahe ahe kiti kon konte kuthe kasa kashi kase cha chi che la na madhye ani pan sang sanga mala amhala tumhi
""".split())
DEVANAGARI_STOPWORDS = set("क्या है हैं कितनी कितना कितने कौन कब कहाँ कहां कैसे का की के को से में मैं हम आप बताओ बताइए चाहिए और भी काय आहे आहेत किती कोण कोणते कुठे कसा कशी कसे चा ची चे ला ना मध्ये आणि पण सांगा मला आम्हाला तुम्ही साठी"
                           .split())

FOLLOWUP_CUES = re.compile(
    r"\b(his|her|their|them|it|its|that|those|this|these|he|she|they|same|also|what about|how about|and the|and his|and her|"
    r"uska|uski|unka|unki|iska|iski|tyacha|tichi|tyanchi|tyache|tyancha|ani)\b|^(and|also|what about|how about|ani|aur)\b",
    re.I,
)


def norm(text: str) -> str:
    text = text.casefold().replace("&amp;", "&")
    text = re.sub(r"[^\w&ऀ-ॿ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def find_departments(text: str) -> list[str]:
    t = norm(text)
    found = []
    for dept, patterns in DEPARTMENTS.items():
        # Upper-case "IT" is the department; lower-case "it" is usually the pronoun.
        if dept == "Information Technology" and re.search(r"\bIT\b", text):
            found.append(dept)
            continue
        if any(re.search(p, t) for p in patterns):
            # "computer engineering (regional language)" also matches plain computer engineering; keep the specific one
            if dept == "Computer Engineering" and "Computer Engineering (Regional Language)" in found:
                continue
            if dept == "Computer Engineering" and "Computer Science & Engineering (AI & ML)" in found and not re.search(r"\bcomputer engineering\b", t):
                continue
            found.append(dept)
    return found


def find_topics(text: str) -> list[str]:
    t = norm(text)
    return [topic for topic, patterns in TOPICS.items() if any(re.search(p, t) for p in patterns)]


def find_fee_subtypes(text: str) -> list[str]:
    t = norm(text)
    return [s for s, patterns in FEE_SUBTYPES.items() if any(re.search(p, t) for p in patterns)]


def find_program(text: str) -> str | None:
    for program, pattern in PROGRAM_PATTERNS.items():
        if re.search(pattern, text, re.I):
            return program
    return None


def find_year_of_study(text: str) -> str | None:
    for code, pattern in YEAR_OF_STUDY.items():
        if re.search(pattern, text, re.I):
            return code
    return None


def find_academic_year(text: str) -> str | None:
    m = ACADEMIC_YEAR_RE.search(text)
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(3))
    if (start + 1) % 100 != end:
        return None
    return f"{start}-{end:02d}"


def infer_source_category(url: str, title: str, text: str = "") -> str:
    hay = (url + " " + title).lower()
    for pattern, category in SOURCE_CATEGORY_RULES:
        if re.search(pattern, hay):
            return category
    topics = find_topics(title + " " + text[:1500])
    return topics[0] if topics else "general"


def infer_source_department(url: str, title: str, text: str = "") -> str:
    host_path = url.lower()
    if "aiml.pccoepune" in host_path:
        return "Computer Science & Engineering (AI & ML)"
    found = find_departments(title + " " + re.sub(r"[/_.-]+", " ", host_path.split("//", 1)[-1]))
    return found[0] if found else ""


def detect_language(text: str) -> str:
    """Return en, hi, mr, hinglish (romanised Hindi) or romanised-mr."""
    deva = len(re.findall(r"[ऀ-ॿ]", text))
    if deva > 2:
        if re.search(r"(आहे|काय|कोण|किती|मध्ये|च्या|ची |चे |सांगा|कुठे|आहेत)", text):
            return "mr"
        return "hi"
    t = f" {norm(text)} "
    mr_hits = len(re.findall(r" (aahe|ahe|kay|kiti|kon|konte|kuthe|madhye|sanga|mala|tumhi|cha|chi|che|kasa|kashi) ", t))
    hi_hits = len(re.findall(r" (kya|hai|hain|kitni|kitna|kitne|kaun|kahan|kaise|batao|bataiye|chahiye|mein|ka|ki|ke|wala|kab) ", t))
    if mr_hits >= 2 and mr_hits >= hi_hits:
        return "romanised-mr"
    if hi_hits >= 2:
        return "hinglish"
    return "en"


LANGUAGE_NAMES = {"en": "English", "hi": "Hindi", "mr": "Marathi", "hinglish": "Hinglish (Romanised Hindi)", "romanised-mr": "Romanised Marathi"}
