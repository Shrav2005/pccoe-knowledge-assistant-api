"""Rule-based taxonomy for the example deployment (PCCOE). Configuration, not knowledge: these aliases help
classify and match text; every factual answer still comes from crawled sources."""
from __future__ import annotations

import difflib
import re

# canonical department -> (slug, alias regexes over normalised text, department website hosts)
DEPARTMENTS: dict[str, tuple[str, list[str], list[str]]] = {
    "Computer Engineering (Regional Language)": ("comp-regional", [r"computer engineering \(?regional", r"comp(uter)? regional", r"regional language computer", r"compregional"], ["compregional.pccoepune.com"]),
    "Computer Science & Engineering (AI & ML)": ("cse-aiml", [r"\bcse\s*\(?\s*ai\s*&?\s*(and\s*)?ml\)?", r"\bai\s*&?\s*(and\s*)?ml\b", r"\baiml\b", r"artificial intelligence (and|&) machine learning"], ["aiml.pccoepune.com"]),
    "Artificial Intelligence & Data Science": ("ai-ds", [r"\bai\s*&?\s*(and\s*)?ds\b", r"\baids\b", r"artificial intelligence (and|&) data science", r"\bdata science\b"], []),
    "Information Technology": ("it", [r"\binformation technology\b", r"\bit (dept|department|branch|engineering|hod|faculty|syllabus|placements?|fees?|students?|labs?)\b", r"\b(dept|department|branch|hod|head) of it\b", r"\bin it (dept|department|branch)\b"], ["it.pccoepune.com"]),
    "Electronics & Telecommunication Engineering": ("entc", [r"\be\s*&\s*tc\b", r"\bentc\b", r"\bextc\b", r"electronics (and|&) tele ?communication"], ["entc.pccoepune.com"]),
    "Electronics Engineering (VLSI Design & Technology)": ("vlsi", [r"\bvlsi\b"], []),
    "Civil Engineering (Regional Language)": ("civil-regional", [r"civil (engineering )?\(?regional", r"\bcivilregional\b", r"regional language civil"], []),
    "Mechanical Engineering": ("mechanical", [r"\bmech(anical)?\b"], ["mechanical.pccoepune.com"]),
    "Civil Engineering": ("civil", [r"\bcivil\b"], ["civil.pccoepune.com"]),
    "Computer Engineering": ("computer", [r"\bcomputer (engg|engineering|dept|department|branch)\b", r"\bcomps?\b", r"\bcs\b", r"\bcomp (dept|department|engg|branch|hod|syllabus)\b", r"\bdepartment of computer\b", r"\bcomputer\b"], ["computer.pccoepune.com"]),
    "Applied Sciences & Humanities (First Year)": ("fe", [r"\bas\s*&\s*h\b", r"applied sciences?", r"\bfirst year (engineering|dept|department)\b", r"\bfe department\b"], ["fe.pccoepune.com"]),
    "Master of Computer Applications (MCA)": ("mca", [r"\bmca\b", r"master of computer applications?"], ["mca.pccoepune.com"]),
    "B.Voc": ("bvoc", [r"\bb\.?\s?voc\b"], []),
}
DEPT_BY_SLUG = {v[0]: k for k, v in DEPARTMENTS.items()}
DEPT_BY_HOST = {h: k for k, v in DEPARTMENTS.items() for h in v[2]}

PROGRAMMES = {
    "B.Tech": ("UG", [r"\bb\.?\s?tech\b", r"\bbachelor of technology\b", r"\bundergraduate\b", r"(?-i:\bB\.?E\.?\b)"]),
    "M.Tech": ("PG", [r"\bm\.?\s?tech\b", r"\bmaster of technology\b", r"(?-i:\bM\.?E\.?\b)"]),
    "MCA": ("PG", [r"\bmca\b"]),
    "MBA": ("PG", [r"\bmba\b"]),
    "Ph.D.": ("Doctoral", [r"\bph\.?\s?d\b", r"\bdoctoral\b"]),
    "B.Voc": ("UG", [r"\bb\.?\s?voc\b"]),
}

TOPICS: dict[str, list[str]] = {
    "fees": [r"\bfees?\b", r"\btuition\b", r"\bfra\b", r"fee structure", r"\bcharges\b", r"\bpayment\b", r"फी", r"शुल्क", r"फीस"],
    "hostel": [r"\bhostels?\b", r"\bmess\b", r"\baccommodation\b", r"छात्रावास", r"वसतिगृह"],
    "placements": [r"\bplacements?\b", r"\bplaced\b", r"\brecruit", r"\bpackage\b", r"\bctc\b", r"\blpa\b", r"\binternships?\b", r"\btraining and placement\b", r"\bt\s*&\s*p\b"],
    "syllabus": [r"\bsyllabus\b", r"\bcurriculum\b", r"\bcourse structure\b", r"\bscheme\b", r"\bsubjects?\b", r"पाठ्यक्रम", r"अभ्यासक्रम"],
    "hod": [r"\bhods?\b", r"\bhead of (the )?(dept|department)\b", r"\bdepartment head\b", r"\bdept head\b", r"\bhead of\b", r"विभाग ?प्रमुख", r"विभागाध्यक्ष"],
    "faculty": [r"\bfaculty\b", r"\bprofessors?\b", r"\bteachers?\b", r"\bteaching staff\b", r"\bdean\b", r"\bprincipal\b", r"\bdirector\b", r"शिक्षक", r"प्राध्यापक"],
    "admissions": [r"\badmissions?\b", r"\bcap round\b", r"\beligibility\b", r"\bintake\b", r"\bseats?\b", r"\bcut ?off\b", r"\bdocuments required\b", r"\bapply\b", r"प्रवेश"],
    "exams": [r"\bexams?\b", r"\bexamination\b", r"\bresults?\b", r"\bgrading\b", r"\bcgpa\b", r"\bsgpa\b", r"\bbacklog\b", r"\bkt\b", r"\breval", r"\bese\b", r"\bise\b", r"\bmse\b", r"परीक्षा"],
    "calendar": [r"\bacademic calendar\b", r"\bcalendar\b", r"\bschedule\b", r"\btime ?table\b", r"\bholidays?\b", r"\bcommence", r"वेळापत्रक"],
    "notices": [r"\bnotices?\b", r"\bcirculars?\b", r"\bannouncements?\b", r"\bnews\b", r"\blatest\b", r"सूचना"],
    "events": [r"\bevents?\b", r"\bfest\b", r"\bcompetitions?\b", r"\bhackathon\b", r"\bworkshops?\b", r"\bseminars?\b"],
    "clubs": [r"\bclubs?\b", r"\bchapters?\b", r"\bsociet(y|ies)\b", r"\bextracurricular\b", r"\bcultural\b", r"\bsports?\b"],
    "scholarship": [r"\bscholarships?\b", r"\bfreeship\b", r"\bebc\b", r"\bmahadbt\b", r"\bfinancial (aid|assistance)\b", r"शिष्यवृत्ती", r"छात्रवृत्ति"],
    "contact": [r"\bhow to reach\b", r"\bdirections?\b", r"\bwhere is\b", r"\bcontact\b", r"\bphone\b", r"\be-?mail\b", r"\baddress\b", r"\blocation\b", r"\bmobile\b", r"संपर्क"],
    "transport": [r"\btransport\b", r"\bbus(es)?\b", r"\bhow to reach\b"],
    "attendance": [r"\battendance\b", r"\bdetention\b", r"\bdefaulter\b", r"उपस्थिती"],
    "rules": [r"\brules?\b", r"\bregulations?\b", r"\bpolic(y|ies)\b", r"\bdress code\b", r"\banti[- ]?ragging\b", r"\bcode of conduct\b", r"\bclause\b", r"नियम"],
    "accreditation": [r"\bnaac\b", r"\bnba\b", r"\bnirf\b", r"\branking\b", r"\baccredit", r"\bautonomous\b", r"\baicte\b", r"\bapproval\b"],
    "facilities": [r"\blibrary\b", r"\blabs?\b", r"\blaborator", r"\bcanteen\b", r"\bgym\b", r"\bwi-?fi\b", r"\bfacilit", r"\binfrastructure\b"],
    "research": [r"\bresearch\b", r"\bpublications?\b", r"\bpatents?\b", r"\bfunded projects?\b"],
    "grievance": [r"\bgrievance\b", r"\bcomplaints?\b", r"\bombudsman\b", r"\bescalat", r"\binternal complaint\b"],
    "programs": [r"\bprogram(me)?s?\b", r"\bcourses? offered\b", r"\bbranches\b", r"\bdepartments? (available|offered)\b", r"\bdegrees?\b"],
    "about": [r"\babout (pccoe|the college|college|the institute|this college)\b", r"\boverview\b", r"\bhistory\b", r"\bvision\b", r"\bmission\b", r"\btell me about\b", r"\bintroduc"],
}

SOURCE_CATEGORY_RULES: list[tuple[str, str]] = [
    (r"fra|fee|fees|tuition", "fees"),
    (r"hostel|mess", "hostel"),
    (r"placement|recruit|training-and-placement|tpo|internship", "placements"),
    (r"syllabus|curriculum|scheme|course-structure|structure", "syllabus"),
    (r"academic-council|hod|faculty|staff|organization-chart|deandesk|director|principal", "faculty"),
    (r"admission|cap-|eligib|intake", "admissions"),
    (r"exam|result|grading|evaluation|coe", "exams"),
    (r"calendar|timetable|time-table|schedule", "calendar"),
    (r"notice|circular|announcement", "notices"),
    (r"news|event|fest|competition|hackathon|workshop", "events"),
    (r"club|chapter|swartarang|cultural|sport|samvaad|art-circle", "clubs"),
    (r"scholar|freeship|welfare", "scholarship"),
    (r"contact", "contact"),
    (r"transport|bus", "transport"),
    (r"rule|regulation|policy|policies|ragging|conduct|discrimination|manual|ordinance", "rules"),
    (r"naac|nba|nirf|approval|aicte|accredit|iqac|quality|ssr|aqar", "accreditation"),
    (r"facilit|library|lab", "facilities"),
    (r"research|patent|publication|phd|journal", "research"),
    (r"grievance|complaint|icc|ombudsman", "grievance"),
    (r"balance|account|audit|financ", "finance"),
    (r"about|vision|mission|history|overview", "about"),
]

FEE_SUBTYPES: dict[str, list[str]] = {
    "tuition": [r"\btuition\b", r"\bcollege fees?\b", r"\bacademic fees?\b", r"\bfra\b", r"\bcourse fees?\b", r"\bb\.?tech fees?\b", r"\bannual fees?\b", r"\bdevelopment fee\b"],
    "hostel": [r"\bhostel\b", r"छात्रावास", r"वसतिगृह"],
    "mess": [r"\bmess\b", r"\bfood\b"],
    "admission": [r"\badmission fees?\b", r"\bregistration fees?\b", r"\bprocessing fees?\b"],
    "examination": [r"\bexam(ination)? fees?\b", r"\breval\w* fees?\b"],
    "transport": [r"\btransport\b", r"\bbus fees?\b"],
    "deposit": [r"\bdeposit\b", r"\bcaution money\b", r"\brefundable\b"],
}

ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8}
ORDINAL_WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8}
SEMESTER_RE = re.compile(
    r"\b(?:sem(?:ester)?\.?\s*[-:]?\s*(?P<a>[1-8]|i{1,3}|iv|vi{0,3}|v)\b"
    r"|(?P<b>[1-8])(?:st|nd|rd|th)\s*sem(?:ester)?\b"
    r"|(?P<c>first|second|third|fourth|fifth|sixth|seventh|eighth)\s+sem(?:ester)?\b"
    r"|\bs(?P<d>[1-8])\b)", re.I)
YEAR_OF_STUDY = {
    "FE": r"(?-i:\bF\.?E\.?\b)|\bfy\b|\bfirst year\b|\b1st year\b",
    "SE": r"(?-i:\bS\.?E\.?\b)|\bsy\b|\bsecond year\b|\b2nd year\b",
    "TE": r"(?-i:\bT\.?E\.?\b)|\bty\b|\bthird year\b|\b3rd year\b",
    "BE": r"(?-i:\bB\.?E\.? (year|students?|syllabus|projects?)\b)|\bfinal year\b|\bfourth year\b|\b4th year\b|\bly\b",
}
YEAR_TO_SEMESTERS = {"FE": [1, 2], "SE": [3, 4], "TE": [5, 6], "BE": [7, 8]}
ACADEMIC_YEAR_RE = re.compile(r"\b(20\d{2})\s*[-–/]\s*(20)?(\d{2})\b")

MULTILINGUAL_TERMS: dict[str, str] = {
    "फी": "fees", "फीस": "fees", "शुल्क": "fees", "छात्रावास": "hostel", "वसतिगृह": "hostel", "होस्टेल": "hostel",
    "प्लेसमेंट": "placement", "पाठ्यक्रम": "syllabus", "अभ्यासक्रम": "syllabus", "प्रवेश": "admission", "परीक्षा": "examination",
    "परिक्षा": "examination", "निकाल": "result", "परिणाम": "result", "सूचना": "notice", "शिष्यवृत्ती": "scholarship",
    "छात्रवृत्ति": "scholarship", "संपर्क": "contact", "पत्ता": "address", "पता": "address", "विभागप्रमुख": "hod",
    "विभाग": "department", "प्रमुख": "head", "विभागाध्यक्ष": "hod", "शिक्षक": "faculty", "प्राध्यापक": "professor",
    "वेळापत्रक": "timetable", "नियम": "rules", "पालक": "parents", "अभिभावक": "parents", "क्लब": "clubs", "बस": "bus",
    "ग्रंथालय": "library", "पुस्तकालय": "library", "कॉलेज": "college", "महाविद्यालय": "college", "संगणक": "computer",
    "कंप्यूटर": "computer", "कॉम्प्युटर": "computer", "मेकॅनिकल": "mechanical", "मैकेनिकल": "mechanical", "सिव्हिल": "civil",
    "सिविल": "civil", "तक्रार": "grievance", "शिकायत": "grievance", "उपस्थिती": "attendance", "उपस्थिति": "attendance",
    "पात्रता": "eligibility", "प्रक्रिया": "process", "मुलींचे": "girls", "लड़कियों": "girls", "मुलांचे": "boys", "मेस": "mess",
    "संशोधन": "research", "सत्र": "semester",
    "fi": "fees", "shulk": "fees", "hostal": "hostel", "pravesh": "admission", "pariksha": "examination", "nikal": "result",
    "suchna": "notice", "sampark": "contact", "vibhag": "department", "pramukh": "head", "shikshak": "faculty",
    "niyam": "rules", "palak": "parents", "takrar": "grievance", "shikayat": "grievance", "upasthiti": "attendance",
    "patrata": "eligibility", "ladkiyon": "girls", "ladkiyo": "girls", "mulinche": "girls", "jevan": "mess", "khana": "mess",
}

STOPWORDS = set("""
a an and are as at be been bro bhai can could do does did for from get got had has have hey hi hello how i if in into is it its
me my of on or our please pls plz sir maam madam tell that the their them there these this those to u ur was we were what
whats when where which who whom whose why will with would you your about any anyone give know need want show find list
also some something regarding related info information details detail kindly okay ok yes no college pccoe pune
kya hai hain kitni kitna kitne kaun kon kab kahan kaha kaise ka ki ke ko se me mein mai main hum tum aap batao bata bataiye
chahiye milega milegi wala wali wale ye yeh vo woh aur bhi ho hota hoti kar karna karo sab
kay aahe ahe kiti konte kuthe kasa kashi kase cha chi che la na madhye ani pan sang sanga mala amhala tumhi
""".split())

# Function words of Romanised Hindi (Hinglish) and Romanised Marathi: they carry no search meaning, must never be
# "spell-corrected" into English corpus words, and their counts tell the two languages apart.
HINGLISH_WORDS = set("""
kya hai hain kitni kitna kitne kaun kahan kaise batao bataiye bataye chahiye mujhe muje humko hamko mera meri mere kyu kyun
kyon nahi nahin nhi hoga hogi hoge sakte sakta sakti konsa kaunsa kisko kisne liye lie milega milegi wala wali wale karna
karo karne aur bhi raha rahi rahe tha thi kuch koi agar toh matlab yaha yahan waha wahan abhi pehle baad
""".split())
MARATHI_ROMAN_WORDS = set("""
kay aahe ahe aahet ahet kiti konte konta konti kuthe kuthla kuthli kasa kashi kase kevha kadhi mala amhala amhi tumhi
tumhala majha maza mazha majhe maze tyacha tichi tyanchi hote asel aste karu kara karava karayche karaycha karaychi
pahije havay hava havi konla konala sathi saathi sanga sangal sangu yeil yete yeto milel milte ani pan che cha chi chya
madhye made nahi naahi vicharayche vicharyache vicharaycha vicharu kontya ithe tithe mhanje
majhi mazi majha mazya majhya shakto shakte shakel shakta zala zali zale jhala jhali ata aata tar pudhe lagel lagtil
lagte milvaycha milavaycha harvla harvle bharli bharle dili dila ghyaycha ghyaychi keli kela kele kuthun tyasathi
kasa kay mhanun karun kinva aamhi tumcha tumchi tumche ahot hoil hotil
""".split())
STOPWORDS |= HINGLISH_WORDS | MARATHI_ROMAN_WORDS
DEVANAGARI_STOPWORDS = set("क्या है हैं कितनी कितना कितने कौन कब कहाँ कहां कैसे का की के को से में मैं हम आप बताओ बताइए चाहिए और भी काय आहे आहेत किती कोण कोणते कुठे कसा कशी कसे चा ची चे ला ना मध्ये आणि पण सांगा मला आम्हाला तुम्ही साठी".split())

VOCABULARY = sorted(set("""
hostel fees fee tuition syllabus curriculum placement placements scholarship scholarships admission admissions examination exam exams
timetable calendar faculty department library transport canteen result results notice notices club clubs attendance eligibility
mess hod computer mechanical civil electronics telecommunication information technology contact address principal director
ragging internship semester professor professors academic regulations rules grievance companies package recruiters seminar
commencement schedule accreditation research hackathon workshop
""".split()))

FOLLOWUP_CUES = re.compile(
    r"\b(his|her|their|them|its|that|those|this|these|he|she|they|same|what about|how about|and the|and his|and her|"
    r"uska|uski|unka|unki|iska|iski|tyacha|tichi|tyanchi|tyache|tyancha)\b|^(and|also|what about|how about|ani|aur)\b", re.I)


def norm(text: str) -> str:
    text = text.casefold().replace("&amp;", "&")
    text = re.sub(r"[^\w&\u0900-\u097F]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def find_departments(text: str) -> list[str]:
    t = norm(text)
    found: list[str] = []
    for dept, (_, patterns, _) in DEPARTMENTS.items():
        if dept == "Information Technology" and re.search(r"\bIT\b", text):
            found.append(dept)
            continue
        if any(re.search(p, t) for p in patterns):
            if dept == "Computer Engineering" and any(d in found for d in ("Computer Engineering (Regional Language)", "Master of Computer Applications (MCA)")) \
                    and not re.search(r"\bcomputer engineering\b|\bcomps?\b", t):
                continue
            if dept == "Computer Engineering" and "Computer Science & Engineering (AI & ML)" in found and not re.search(r"\bcomputer engineering\b", t):
                continue
            if dept == "Civil Engineering" and "Civil Engineering (Regional Language)" in found:
                continue
            found.append(dept)
    return found


def find_topics(text: str) -> list[str]:
    t = norm(text)
    return [topic for topic, pats in TOPICS.items() if any(re.search(p, t) for p in pats)]


def find_fee_subtypes(text: str) -> list[str]:
    t = norm(text)
    return [s for s, pats in FEE_SUBTYPES.items() if any(re.search(p, t) for p in pats)]


def find_programmes(text: str) -> list[str]:
    return [p for p, (_, pats) in PROGRAMMES.items() if any(re.search(x, text, re.I) for x in pats)]


def find_semesters(text: str) -> list[int]:
    out = []
    for m in SEMESTER_RE.finditer(text):
        raw = next(g for g in (m.group("a"), m.group("b"), m.group("c"), m.group("d")) if g)
        raw = raw.lower()
        n = int(raw) if raw.isdigit() else ROMAN.get(raw) or ORDINAL_WORDS.get(raw)
        if n and n not in out:
            out.append(n)
    return out


def find_year_of_study(text: str) -> str | None:
    for code, pat in YEAR_OF_STUDY.items():
        if re.search(pat, text, re.I):
            return code
    return None


def find_academic_years(text: str) -> list[str]:
    out = []
    for m in ACADEMIC_YEAR_RE.finditer(text):
        start, end = int(m.group(1)), int(m.group(3))
        if (start + 1) % 100 == end:
            y = f"{start}-{end:02d}"
            if y not in out:
                out.append(y)
    return out


def infer_category(url: str, title: str, text: str = "") -> str:
    hay = (url + " " + title).lower()
    for pattern, category in SOURCE_CATEGORY_RULES:
        if re.search(pattern, hay):
            return category
    topics = find_topics(title + " " + text[:1500])
    return topics[0] if topics else "general"


def infer_department(url: str, title: str = "") -> str | None:
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if host in DEPT_BY_HOST:
        return DEPT_BY_HOST[host]
    found = find_departments(title + " " + re.sub(r"[/_.\-%]+", " ", urlparse(url).path))
    return found[0] if len(found) == 1 else None


def correct_typos(text: str) -> list[str]:
    out = []
    for word in re.findall(r"[a-z]{4,}", text.casefold()):
        if word in VOCABULARY or word in STOPWORDS or word in MULTILINGUAL_TERMS:
            continue
        m = difflib.get_close_matches(word, VOCABULARY, n=1, cutoff=0.8)
        if m:
            out.append(m[0])
    return out


def translate_terms(text: str) -> list[str]:
    out = []
    for word in re.findall(r"[\w\u0900-\u097F]+", text.casefold()):
        mapped = MULTILINGUAL_TERMS.get(word)
        if mapped is None and re.search(r"[\u0900-\u097F]", word):
            for suf in ("मध्ये", "साठी", "च्या", "ांचे", "ांची", "चे", "ची", "चा", "ला", "ना", "ों", "ें"):
                if word.endswith(suf) and MULTILINGUAL_TERMS.get(word[: -len(suf)]):
                    mapped = MULTILINGUAL_TERMS[word[: -len(suf)]]
                    break
        if mapped:
            out.extend(mapped.split())
    return list(dict.fromkeys(out))


MARATHI_DEVANAGARI = set("आहे आहेत काय कोण कोणते कोणता किती मध्ये च्या सांगा कुठे मला येईल करता पाहिजे हवे हवा तुम्ही आम्हाला "
                         "कसे कसा साठी आणि पण होते असेल मिळेल करू करायचे विचारायचे नाही".split())
HINDI_DEVANAGARI = set("है हैं क्या कौन कितनी कितना कितने कहाँ कहां कैसे मुझे चाहिए मैं में बताइए बताओ सकते सकता होगा नहीं "
                       "और भी लिए मिलेगा मिलेगी वाला करना".split())


def detect_language(text: str) -> str:
    """en | hi | mr | hinglish | romanised-mr, decided by counting each language's own function words."""
    deva = re.findall(r"[ऀ-ॿ]+", text)
    if len("".join(deva)) > 2:
        mr = sum(w in MARATHI_DEVANAGARI for w in deva)
        hi = sum(w in HINDI_DEVANAGARI for w in deva)
        return "mr" if mr > hi else ("hi" if hi > mr else ("mr" if re.search(r"(आहे|येईल|मला|च्या)", text) else "hi"))
    words = norm(text).split()
    # Marathi verb forms "karaycha / milvaychi / ghyayche" are distinctive even when the word itself is not listed
    mr = sum(w in MARATHI_ROMAN_WORDS or bool(re.search(r"[a-z]{2}(aycha|aychi|ayche|aychya|ychi|ycha)$", w)) for w in words)
    hi = sum(w in HINGLISH_WORDS for w in words)
    if max(mr, hi) >= 2 or (max(mr, hi) == 1 and len(words) <= 4):
        return "romanised-mr" if mr > hi else "hinglish"
    return "en"


LANGUAGE_NAMES = {"en": "English", "hi": "Hindi written in Devanagari script (हिंदी), not in English letters",
                  "mr": "Marathi written in Devanagari script (मराठी), not in English letters", "hinglish": "Hinglish: Hindi grammar written in English letters (hai, ke liye, mein, aur, kar sakte ho), not Marathi",
                  "romanised-mr": "Romanised Marathi: Marathi grammar and words written in English letters (aahe, sathi, madhe, ani, kinva, karu shakta, milel, lagel), never Hindi words such as hai, ka, ki, mein, ya, aur, kar sakte"}


def content_terms(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9&]+|[\u0900-\u097F]+", norm(text))
    return list(dict.fromkeys(w for w in words if w not in STOPWORDS and w not in DEVANAGARI_STOPWORDS and (len(w) > 1 or w.isdigit())))
