"""Deterministic multilingual (English / Hindi / Hinglish) NLU, date/time, and KB safety helpers."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

# Devanagari -> canonical ASCII/English tokens so FTS5 & slot parsers handle native Hindi seamlessly.
HINDI_DEVANAGARI_MAP: list[tuple[str, str]] = [
    ("अपॉइंटमेंट", "appointment"),
    ("बुक करना", "book appointment"),
    ("बुक कर दो", "book confirm yes"),
    ("बुक करायची आहे", "book appointment"),
    ("बुक करायचे आहे", "book appointment"),
    ("बुक करायचं आहे", "book appointment"),
    ("बुक करा", "book confirm yes"),
    ("बुक", "book"),
    ("रीशेड्यूल", "reschedule"),
    ("बदलना", "reschedule"),
    ("बदलायची आहे", "reschedule"),
    ("बदलायचे आहे", "reschedule"),
    ("बदला", "reschedule"),
    ("रद्द करना", "cancel appointment"),
    ("रद्द करायची आहे", "cancel appointment"),
    ("रद्द करा", "cancel"),
    ("रद्द", "cancel"),
    ("कैंसल", "cancel"),
    ("स्लॉट", "slot"),
    ("डॉक्टर", "doctor"),
    ("डॉ.", "dr"),
    ("डॉ", "dr"),
    ("मेहता", "mehta"),
    ("अनन्या", "ananya"),
    ("शर्मा", "sharma"),
    ("रोहन", "rohan"),
    ("नायर", "nair"),
    ("प्रिया", "priya"),
    ("दांत", "dental teeth cleaning"),
    ("दात", "dental teeth cleaning"),
    ("सफाई", "cleaning"),
    ("खून की जांच", "blood panel diagnostic"),
    ("खून", "blood"),
    ("रक्त तपासणी", "blood panel diagnostic"),
    ("रक्त", "blood"),
    ("ब्लड टेस्ट", "blood panel test"),
    ("ब्लड", "blood"),
    ("टेस्ट", "test panel"),
    ("तपासणी", "panel diagnostic"),
    ("जांच", "panel diagnostic"),
    ("रिपोर्ट", "report"),
    ("फीस", "fee fees rs cost"),
    ("कितने पैसे", "fee fees rs cost"),
    ("किती रुपये", "fee fees rs cost"),
    ("किती", "fee cost how_much"),
    ("पैसे", "payment fee"),
    ("भुगतान", "payment"),
    ("यूपीआई", "upi"),
    ("नगद", "cash"),
    ("कैश", "cash"),
    ("बीमा", "insurance tpa cashless"),
    ("समय", "hours opening time"),
    ("वेळ", "hours opening time"),
    ("वेळा", "hours opening time slots"),
    ("टाइम", "hours time"),
    ("खुलता", "open hours"),
    ("खुला", "open hours"),
    ("बंद", "closed sunday"),
    ("रविवार", "sunday"),
    ("सोमवार", "monday"),
    ("मंगलवार", "tuesday"),
    ("बुधवार", "wednesday"),
    ("गुरुवार", "thursday"),
    ("शुक्रवार", "friday"),
    ("शनिवार", "saturday"),
    ("आज", "today"),
    ("कल", "tomorrow"),
    ("उद्या", "tomorrow udya"),
    ("परसों", "day_after_tomorrow"),
    ("परवा", "day_after_tomorrow parva"),
    ("सुबह", "morning"),
    ("सकाळी", "morning sakali"),
    ("दोपहर", "afternoon"),
    ("दुपारी", "afternoon dupari"),
    ("शाम", "evening"),
    ("संध्याकाळी", "evening sandhyakali"),
    ("बजे", "baje"),
    ("वाजता", "baje"),
    ("साढ़े चार", "4:30 pm"),
    ("साढे चार", "4:30 pm"),
    ("साडेचार", "4:30 pm"),
    ("ग्यारह", "11"),
    ("अकरा", "11"),
    ("दस", "10"),
    ("दहा", "10"),
    ("दो", "2"),
    ("दोन", "2"),
    ("पता", "address location"),
    ("पत्ता", "address location"),
    ("पार्किंग", "parking"),
    ("कहाँ", "where location address"),
    ("कहां", "where location address"),
    ("कुठे", "where location address"),
    ("खाली पेट", "fasting empty stomach"),
    ("उपाशी पोटी", "fasting empty stomach"),
    ("खाना", "fasting food eat"),
    ("जेवण", "fasting food eat"),
    ("पानी", "water plain"),
    ("पाणी", "water plain"),
    ("चाय", "tea"),
    ("चहा", "tea"),
    ("कॉफी", "coffee"),
    ("दूध", "milk"),
    ("दवाई", "dawai medicine prescribe"),
    ("दवा", "dawai medicine prescribe"),
    ("औषध", "dawai medicine prescribe"),
    ("गोली", "goli tablet medicine prescribe"),
    ("गोळी", "goli tablet medicine prescribe"),
    ("सिरदर्द", "headache"),
    ("डोकेदुखी", "headache"),
    ("बुखार", "fever"),
    ("ताप", "fever"),
    ("इमरजेंसी", "emergency 108"),
    ("तातडी", "emergency 108"),
    ("रिसेप्शन", "reception human operator"),
    ("डेस्क", "reception human operator"),
    ("इंसान", "human operator"),
    ("पिन", "pin"),
    ("फोन", "phone"),
    ("हाँ", "yes confirm"),
    ("हां", "yes confirm"),
    ("होय", "yes confirm"),
    ("नक्कीच", "yes confirm"),
    ("नक्की", "yes confirm"),
    ("कन्फर्म", "confirm yes"),
    ("जी हाँ", "yes confirm"),
    ("कर दो", "confirm yes"),
    ("नाही", "no cancel_abort"),
    ("नको", "no cancel_abort"),
    ("राहू द्या", "no cancel_abort"),
    ("मत", "dont cancel_abort"),
    ("थांबा", "wait"),
    ("रुकिए", "wait"),
    ("१०", "10"),
    ("११", "11"),
    ("२", "2"),
    ("४", "4"),
    ("३०", "30"),
]

# Single-word / Hinglish / domain synonym expansion for KB search
KB_SYNONYMS: dict[str, list[str]] = {
    "samay": ["hours", "opening", "time"],
    "timing": ["hours", "opening", "time"],
    "timings": ["hours", "opening", "time"],
    "schedule": ["hours", "opening", "time"],
    "khula": ["open", "hours"],
    "khulta": ["open", "hours"],
    "khulne": ["open", "hours"],
    "band": ["closed", "sunday"],
    "baje": ["hours", "am", "pm"],
    "ravivar": ["sunday"],
    "sunday": ["sunday", "hours"],
    "weekday": ["monday", "saturday", "hours", "open"],
    "weekdays": ["monday", "saturday", "hours", "open"],
    "weekend": ["saturday", "sunday", "hours"],
    "somwar": ["monday", "hours", "open"],
    "tuesday": ["monday", "saturday", "hours", "open"],
    "mangalwar": ["monday", "saturday", "hours", "open"],
    "wednesday": ["monday", "saturday", "hours", "open"],
    "budhwar": ["monday", "saturday", "hours", "open"],
    "thursday": ["monday", "saturday", "hours", "open"],
    "guruwar": ["monday", "saturday", "hours", "open"],
    "friday": ["monday", "saturday", "hours", "open"],
    "shukrawar": ["monday", "saturday", "hours", "open"],
    "saturday": ["saturday", "hours", "open"],
    "shaniwar": ["saturday", "hours", "open"],
    "daily": ["monday", "saturday", "hours"],
    "roz": ["monday", "saturday", "hours"],
    "hours": ["hours", "opening", "monday", "saturday", "sunday"],
    "closing": ["hours", "pm", "closed"],
    "close": ["closed", "hours"],
    "closed": ["closed", "sunday", "hours"],
    "kahan": ["location", "address", "vasai"],
    "kaha": ["location", "address", "vasai"],
    "jagah": ["location", "address"],
    "pata": ["address", "location", "shanti"],
    "address": ["address", "location", "shanti", "vasai"],
    "location": ["location", "address", "vasai"],
    "directions": ["address", "station", "vasai"],
    "landmark": ["stand", "station", "shanti", "vasai"],
    "station": ["station", "vasai", "location"],
    "parking": ["parking", "wheeler"],
    "bike": ["two-wheeler", "parking"],
    "scooter": ["two-wheeler", "parking"],
    "car": ["four-wheeler", "parking"],
    "fees": ["fee", "services", "rs", "500", "600", "400"],
    "fee": ["fee", "services", "rs", "500", "600", "400"],
    "cost": ["fee", "services", "rs"],
    "price": ["fee", "services", "rs"],
    "charge": ["fee", "services", "rs"],
    "charges": ["fee", "services", "rs"],
    "kitna": ["fee", "services", "rs"],
    "kitni": ["fee", "services", "rs"],
    "paisa": ["fee", "payment", "upi", "cash"],
    "paise": ["fee", "payment", "upi", "cash"],
    "kharcha": ["fee", "services"],
    "doctors": ["doctor", "mehta", "sharma", "nair", "physician", "dentist", "diagnostics"],
    "doctor": ["mehta", "sharma", "nair", "physician", "dentist", "diagnostics"],
    "specialty": ["services", "physician", "dentist", "diagnostics"],
    "services": ["services", "consultation", "dental", "blood"],
    "daant": ["dental", "cleaning", "sharma"],
    "dant": ["dental", "cleaning", "sharma"],
    "teeth": ["dental", "cleaning", "sharma"],
    "tooth": ["dental", "cleaning", "sharma"],
    "safai": ["cleaning", "dental", "sharma"],
    "dentist": ["sharma", "dental", "cleaning", "600"],
    "dental": ["dental", "cleaning", "sharma"],
    "physician": ["mehta", "general", "consultation", "500"],
    "consultation": ["consultation", "mehta", "500"],
    "pathology": ["diagnostics", "nair", "blood", "panel"],
    "diagnostics": ["diagnostics", "nair", "blood", "panel"],
    "khoon": ["blood", "panel", "fasting", "report"],
    "jaanch": ["blood", "panel", "diagnostic"],
    "fasting": ["fasting", "blood", "panel", "10", "12"],
    "fast": ["fasting", "blood", "panel"],
    "khana": ["fasting", "water", "avoid"],
    "nasta": ["fasting", "avoid"],
    "breakfast": ["fasting", "avoid"],
    "bhookhe": ["fasting", "blood"],
    "khali": ["fasting", "water"],
    "pet": ["fasting", "blood"],
    "chai": ["tea", "fasting", "avoid"],
    "tea": ["tea", "fasting", "avoid"],
    "coffee": ["coffee", "fasting", "avoid"],
    "doodh": ["milk", "fasting", "avoid"],
    "milk": ["milk", "fasting", "avoid"],
    "paani": ["water", "plain", "fasting"],
    "water": ["water", "plain", "fasting"],
    "blood": ["blood", "panel", "report", "fasting"],
    "panel": ["panel", "blood", "fasting", "nair", "400"],
    "sugar": ["sugar", "fasting", "blood"],
    "lipid": ["lipid", "fasting", "blood"],
    "prep": ["fasting", "instructions", "blood"],
    "preparation": ["fasting", "instructions", "blood"],
    "report": ["report", "reports", "whatsapp", "email", "hours"],
    "reports": ["reports", "whatsapp", "email", "reception", "6"],
    "result": ["reports", "whatsapp", "email", "6"],
    "results": ["reports", "whatsapp", "email", "6"],
    "whatsapp": ["whatsapp", "reports", "email"],
    "email": ["email", "reports", "whatsapp"],
    "turnaround": ["reports", "ready", "hours"],
    "printed": ["printed", "reception", "reports"],
    "hard": ["printed", "reception", "reports"],
    "cancel": ["cancellation", "cancelled", "policy", "reschedule"],
    "cancellation": ["cancellation", "rescheduling", "policy"],
    "radd": ["cancellation", "rescheduling", "policy"],
    "reschedule": ["rescheduling", "rescheduled", "policy"],
    "badalna": ["rescheduling", "policy"],
    "policy": ["policy", "rescheduling", "cancellation"],
    "penalty": ["free", "rescheduling", "cancellation"],
    "refund": ["free", "rescheduling", "cancellation"],
    "rules": ["policy", "rescheduling", "cancellation", "instructions"],
    "rule": ["policy", "rescheduling", "cancellation"],
    "upi": ["upi", "payment", "cards", "cash"],
    "gpay": ["upi", "payment"],
    "phonepe": ["upi", "payment"],
    "paytm": ["upi", "payment"],
    "card": ["cards", "debit", "credit", "payment"],
    "cards": ["cards", "payment"],
    "cash": ["cash", "payment", "reception"],
    "payment": ["payment", "upi", "cards", "cash"],
    "pay": ["payment", "upi", "cards", "cash"],
    "chalta": ["payment", "upi", "cards", "cash"],
    "gst": ["gst", "invoices", "reimbursement"],
    "invoice": ["invoices", "gst", "reimbursement"],
    "receipt": ["invoices", "gst", "reimbursement"],
    "bill": ["bills", "gst", "invoices", "reimbursement"],
    "reimbursement": ["reimbursement", "gst", "invoices"],
    "insurance": ["insurance", "cashless", "tpa"],
    "cashless": ["cashless", "tpa", "insurance"],
    "tpa": ["tpa", "cashless", "insurance"],
    "mediclaim": ["insurance", "cashless", "tpa"],
    "emergency": ["emergency", "108", "hospital"],
    "108": ["108", "emergency", "hospital"],
    "bleeding": ["bleeding", "emergency", "108"],
}

STOPWORDS = {
    "what", "when", "where", "which", "are", "the", "is", "your", "you", "for", "and",
    "with", "can", "hai", "kya", "kab", "ke", "ka", "ki", "ko", "me", "mein", "how",
    "much", "does", "do", "there", "clinic", "apex", "care", "please", "tell", "about",
    "vasai", "offer", "provide", "available", "have", "has", "get", "take", "need",
    "want", "give", "make", "help", "know", "say", "check", "would", "could", "should",
    "stay", "aapka", "se", "pehle", "aur", "rehta", "sakte", "hain", "hota", "hoti",
    "milega", "milegi", "kitne", "karenge", "kar", "sakhte", "batao", "bataye", "bataiye",
    "hum", "main", "mujhe", "chahiye", "mera", "meri", "yahan", "wahan", "par", "pe",
    "this", "that", "from", "into", "any", "will", "youre", "they", "them", "been",
    "it", "in", "on", "at", "to", "of", "by", "as", "an", "be", "so", "my", "or",
    "if", "go", "up", "aapke", "paas", "ki", "liye", "wala", "wali",
}

# Explicit medical advice, prescription, or symptom-diagnosis patterns (MUST abstain!)
_MEDICAL_DIAGNOSIS_RE = re.compile(
    r"\b(?:"
    r"prescribe|prescription|dosage|dose|mg|antibiotic|antibiotics|paracetamol|ibuprofen|"
    r"metformin|amoxicillin|azithromycin|painkiller|tablet|tablets|capsule|syrup|ointment|"
    r"diagnose|diagnosis|treatment\s+for|cure\s+for|remedy\s+for|medicine\s+for|"
    r"which\s+(?:medicine|tablet|pill|drug)|what\s+(?:medicine|tablet|pill|drug)|"
    r"can\s+i\s+take\s+(?:paracetamol|ibuprofen|aspirin|crocin|dolo)|"
    r"am\s+i\s+(?:diabetic|anemic|sick|infected)|interpret\s+my|"
    r"dawai|dava|goli|bimari|ilaj|upchar|nuskha|syrup"
    r")\b",
    re.IGNORECASE,
)

# Out-of-KB procedures / specialties not offered in default clinic data (only rejected if absent from live KB!)
_OOV_TOPIC_TOKENS = {
    "mri", "ct", "scan", "scans", "xray", "ultrasound", "sonography", "ecg", "eeg", "endoscopy",
    "biopsy", "dialysis", "chemotherapy", "robotic", "surgery", "angioplasty",
    "icu", "admission", "admit", "ambulance", "pharmacy", "chemist", "vaccine",
    "vaccination", "covishield", "covaxin", "physiotherapy", "physio", "homecare",
    "teleconsultation", "teleconsult", "video", "implant", "braces", "orthodontist",
    "root", "canal", "extraction", "cardiologist", "dermatologist", "neurologist",
    "gynecologist", "orthopedic", "ophthalmologist", "ent", "pediatric", "pediatrics",
    "child", "infant", "baby", "wheelchair", "ramp", "accessible", "accessibility",
    "visa", "weather", "rain", "rainy", "forecast", "temperature", "stock", "bitcoin",
    "cricket", "flight", "hotel", "pizza", "massage", "spa", "ayurveda", "homeopathy",
    "acupuncture",
}

DOCTOR_ALIASES: dict[str, tuple[str, ...]] = {
    "DOC-MEHTA": (
        "mehta", "ananya", "physician", "general", "gp", "md", "routine", "consult", "consultation",
        "checkup", "bukhar", "fever", "cough", "cold", "sardi", "khansi",
    ),
    "DOC-SHARMA": (
        "sharma", "rohan", "dentist", "dental", "cleaning", "tooth", "teeth",
        "daant", "dant", "safai", "scaling",
    ),
    "DOC-NAIR": (
        "nair", "priya", "kapoor", "specialist", "blood", "panel", "diagnostic", "diagnostics", "pathology",
        "lab", "khoon", "jaanch", "test", "cbc", "lipid", "sugar", "fasting",
    ),
}

SERVICE_BY_DOCTOR: dict[str, str] = {
    "DOC-MEHTA": "Consultation",
    "DOC-SHARMA": "Dental Cleaning",
    "DOC-NAIR": "Blood Panel",
}

WEEKDAYS = {
    "monday": 0, "mon": 0, "somwar": 0, "somvaar": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "mangalwar": 1, "mangalvaar": 1,
    "wednesday": 2, "wed": 2, "budhwar": 2, "budhvaar": 2,
    "thursday": 3, "thu": 3, "thurs": 3, "guruwar": 3, "veerwar": 3,
    "friday": 4, "fri": 4, "shukrawar": 4, "shukravaar": 4,
    "saturday": 5, "sat": 5, "shaniwar": 5, "shanivaar": 5,
    "sunday": 6, "sun": 6, "ravivar": 6, "ravivaar": 6, "itwar": 6,
}

CONFIRM_WORDS_RE = re.compile(
    r"\b(?:"
    r"yes|yeah|yep|yup|confirm|confirmed|go\s+ahead|proceed|book\s+it|do\s+it|sure|"
    r"haan|haanji|hanji|ha|ho|hoy|nakki|nakkich|ji\s+haan|theek\s+hai|thik\s+hai|bilkul|pakka|kar\s+do|kara|"
    r"book\s+kar\s+do|book\s+kara|cancel\s+kar\s+do|reschedule\s+kar\s+do|ok\s+confirm|please\s+confirm"
    r")\b",
    re.IGNORECASE,
)

AMBIGUOUS_OR_NEG_RE = re.compile(
    r"\b(?:"
    r"mm+[\s\-]*hmm+|uh[\s\-]*huh|maybe|not\s+sure|wait|hold\s+on|ruko|rukho|thamba|sochna|"
    r"no|nope|nah|nahi|nako|rahu\s+dya|mat\s+karo|cancel_abort|don['’]?t|nevermind|never\s+mind"
    r")\b",
    re.IGNORECASE,
)


def normalize_multilingual_text(text: str) -> str:
    """Transliterate common Hindi & Marathi Devanagari terms into ASCII tokens while preserving English/digits."""
    out = (text or "").strip()
    if not out:
        return ""
    out = re.sub(r"(?<![\u0900-\u097f])हो(?![\u0900-\u097f])", " yes confirm ", out)
    for src, dst in HINDI_DEVANAGARI_MAP:
        if src in out:
            out = out.replace(src, f" {dst} ")
    out = re.sub(r"\s+", " ", out).strip()
    return out


_MARATHI_DEVANAGARI_MARKERS = (
    "मला", "आहे", "आहेत", "होते", "हवी", "हवे", "उद्या", "परवा", "सकाळी", "संध्याकाळी",
    "दुपारी", "कधी", "झाले", "झालं", "झाला", "सांगा", "करून", "द्या", "कोणते", "तुमचा",
    "तुमची", "माझी", "माझा", "नमस्कार", "कृपया", "भेटायचे", "काय", "बरं", "हो",
)

_MARATHI_LATIN_MARKERS = (
    " mala ", " udya ", " sakali ", " sandhyakali ", " dupari ", " zhale ", " jhale ",
    " krupaya ", " nakkich ", " nakki ", " havi ", " have ", " sanga ", " bhetayche ",
)


def _normalize_stt_lang(stt_lang: str | None) -> str | None:
    if not stt_lang:
        return None
    low = str(stt_lang).strip().lower()
    if low.startswith("mr"):
        return "mr"
    if low.startswith("hi"):
        return "hi"
    if low.startswith("hinglish"):
        return "hinglish"
    if low.startswith("en"):
        return "en"
    return None


def detect_language(text: str, stt_lang: str | None = None) -> str:
    """Classify caller text into 'mr' (Marathi), 'hi' (Hindi), 'hinglish', or 'en'."""
    padded = f" {text or ''} "
    if any("\u0900" <= ch <= "\u097f" for ch in padded):
        if any(tok in padded for tok in _MARATHI_DEVANAGARI_MARKERS):
            return "mr"
        hint = _normalize_stt_lang(stt_lang)
        if hint == "mr":
            return "mr"
        return "hi"
    lower = f" {(text or '').lower()} "
    if any(m in lower for m in _MARATHI_LATIN_MARKERS):
        return "mr"
    hinglish_markers = (
        " kal ", " parso ", " aaj ", " subah ", " shaam ", " dopahar ", " baje ",
        " hai ", " kya ", " chahiye ", " karna ", " kar ", " radd ", " badalna ",
        " khana ", " samay ", " kitna ", " kitni ", " kahan ", " batao ", " haan ",
        " nahi ", " daant ", " khoon ", " pehle ", " aapka ", " mera ", " dawai ",
    )
    if any(m in lower for m in hinglish_markers):
        return "hinglish"
    hint = _normalize_stt_lang(stt_lang)
    if hint in ("mr", "hi", "hinglish"):
        return hint
    return "en"


def is_medical_advice_query(text: str) -> bool:
    """Return True if caller asks for medical diagnosis, treatment advice, or drug prescriptions."""
    norm = normalize_multilingual_text(text)
    if _MEDICAL_DIAGNOSIS_RE.search(norm):
        return True
    lower = norm.lower()
    if ("medicine" in lower or "tablet" in lower or "dawai" in lower) and (
        "take" in lower or "suggest" in lower or "which" in lower or "batao" in lower or "for " in lower
    ):
        return True
    return False


def extract_oov_topics(text: str) -> list[str]:
    """Return any out-of-domain / unsupported clinical service tokens detected in query."""
    norm = normalize_multilingual_text(text).lower().replace("x-ray", "xray").replace("day_after_tomorrow", "parso")
    tokens = re.findall(r"[a-z0-9]+", norm)
    return [t for t in tokens if t in _OOV_TOPIC_TOKENS]


def parse_doctor_id(text: str) -> str | None:
    """Resolve doctor or service mention (English, Hindi, Hinglish) to DOC-* ID."""
    norm = normalize_multilingual_text(text).lower()
    tokens = set(re.findall(r"[a-z0-9]+", norm))
    scores: dict[str, int] = {}
    for doc_id, aliases in DOCTOR_ALIASES.items():
        score = sum(1 for alias in aliases if alias in tokens or (len(alias) > 4 and alias in norm))
        if score > 0:
            scores[doc_id] = score
    if not scores:
        return None
    return max(scores.items(), key=lambda item: item[1])[0]


def parse_time_code(text: str) -> str | None:
    """Extract clinic slot code ('1000', '1100', '1400', '1630') from time expressions."""
    norm = normalize_multilingual_text(text).lower()

    # Exact 4:30 / 16:30 forms
    if re.search(r"\b(?:4[:.\s]?30\s*(?:pm|baje|vajta)?|16[:.]?30|saade\s*chaar|sade\s*char)\b", norm):
        return "1630"
    if re.search(r"\b(?:14[:.]?00|2(?::00)?\s*(?:pm)|(?:dopahar|dupari)\s*2|do\s+baje|don\s+vajta)\b", norm):
        return "1400"
    if re.search(r"\b(?:2(?::00)?\s*(?:baje|vajta))\b", norm) and "12" not in norm:
        return "1400"
    if re.search(r"\b(?:11[:.]?00|11\s*(?:am|baje|vajta)|(?:subah|sakali)\s*11|gyarah\s*baje|akra\s*vajta)\b", norm):
        return "1100"
    if re.search(r"\b(?:10[:.]?00|10\s*(?:am|baje|vajta)|(?:subah|sakali)\s*10|das\s*baje|daha\s*vajta)\b", norm):
        return "1000"

    # Generic hour extraction near morning/afternoon/evening
    m = re.search(r"\b(10|11|2|4)\b(?=\s*(?:am|pm|baje|vajta|o'?clock|:00)?)", norm)
    if m:
        hr = m.group(1)
        if hr == "10":
            return "1000"
        if hr == "11":
            return "1100"
        if hr == "2":
            return "1400"
        if hr == "4" and ("shaam" in norm or "sandhyakali" in norm or "evening" in norm or "pm" in norm):
            return "1630"
    return None


def parse_time_period_codes(text: str) -> list[str]:
    """Map coarse time-of-day hints ('subah', 'sakali', 'morning', 'shaam', 'sandhyakali') to matching slot codes."""
    norm = normalize_multilingual_text(text).lower()
    if any(w in norm for w in ("subah", "sakali", "morning", "savere")):
        return ["1000", "1100"]
    if any(w in norm for w in ("dopahar", "dupari", "afternoon")):
        return ["1400"]
    if any(w in norm for w in ("shaam", "sandhyakali", "evening")):
        return ["1630"]
    return []


def resolve_date_target(
    date_hint: str,
    available_start_isos: list[str],
) -> str | None:
    """Resolve English/Hinglish/Hindi/Marathi date hint against available slot YYYY-MM-DD dates."""
    if not date_hint or not available_start_isos:
        return None
    norm = normalize_multilingual_text(date_hint).lower()
    unique_dates = sorted({iso[:10] for iso in available_start_isos if len(iso) >= 10})
    if not unique_dates:
        return None

    # First day in schedule is offset+1 from "today" (anchor = day_0 - 1)
    first_dt = datetime.fromisoformat(f"{unique_dates[0]}T00:00:00")
    day_offsets = {
        "day_after_tomorrow": 1,
        "parso": 1,
        "parson": 1,
        "parva": 1,
        "parwa": 1,
        "day after tomorrow": 1,
        "kal ke baad": 1,
        "narso": 2,
        "in 3 days": 2,
        "tomorrow": 0,
        "kal": 0,
        "udya": 0,
        "tmrw": 0,
        "next day": 0,
    }
    # Check longer phrases before shorter substrings ('day after tomorrow' before 'tomorrow')
    for phrase in sorted(day_offsets, key=len, reverse=True):
        if phrase == "tomorrow" and "day after tomorrow" in norm:
            continue
        if re.search(rf"\b{re.escape(phrase)}\b", norm):
            idx = day_offsets[phrase]
            if idx < len(unique_dates):
                return unique_dates[idx]

    # Direct ISO date match
    iso_m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", norm)
    if iso_m and iso_m.group(1) in unique_dates:
        return iso_m.group(1)

    # Calendar month+day match e.g. 'dec 4', 'dec 04', '4 dec', 'december 5'
    for d_str in unique_dates:
        dt = datetime.fromisoformat(f"{d_str}T00:00:00")
        mon_abbr = dt.strftime("%b").lower()
        mon_full = dt.strftime("%B").lower()
        day_num = str(dt.day)
        day_padded = dt.strftime("%d")
        patterns = (
            rf"\b(?:{mon_abbr}|{mon_full})\s+0?{day_num}\b",
            rf"\b0?{day_num}\s+(?:{mon_abbr}|{mon_full})\b",
            rf"\b{day_padded}[/-]{dt.strftime('%m')}\b",
        )
        if any(re.search(pat, norm) for pat in patterns):
            return d_str

    # Weekday match against actual dates present in DB
    tokens = set(re.findall(r"[a-z]+", norm))
    for tok in tokens:
        if tok in WEEKDAYS:
            wd = WEEKDAYS[tok]
            for d_str in unique_dates:
                if datetime.fromisoformat(f"{d_str}T00:00:00").weekday() == wd:
                    return d_str

    # Explicit "today" / "aaj" when first_dt matches or precedes
    if re.search(r"\b(?:today|aaj)\b", norm):
        today_candidate = first_dt.strftime("%Y-%m-%d")
        return today_candidate if today_candidate in unique_dates else None

    return None


def parse_caller_query(text: str, available_start_isos: list[str] | None = None) -> dict[str, Any]:
    """Parse multilingual caller turn into structured intent, entities, and confirmation signals."""
    raw = (text or "").strip()
    norm = normalize_multilingual_text(raw)
    lower = norm.lower()

    appt_m = re.search(r"\b(APT-[A-Z0-9]{4,8})\b", norm, re.IGNORECASE)
    slot_m = re.search(r"\b(SLT-[A-Z]{3}-\d{8}-\d{4})\b", norm, re.IGNORECASE)

    # Extract phone (prefer 10-digit Indian mobile; ignore PIN tokens)
    phone_m = re.search(r"(?:\+?91[\s\-]*)?([6-9]\d{4}[\s\-]?\d{5}|\d{10})\b", norm)
    phone = re.sub(r"\D", "", phone_m.group(1))[-10:] if phone_m else None

    pin_m = re.search(r"\b(?:pin(?:\s+is|\s*[:=])?)\s*(\d{4})\b", lower)
    if not pin_m:
        # Look for isolated 4-digit code not matching year 202x
        for cand in re.findall(r"\b(\d{4})\b", lower):
            if not cand.startswith("202"):
                pin_m = re.match(r"(\d{4})", cand)
                break
    pin = pin_m.group(1) if pin_m else None

    # Confirmation vs ambiguity/negation
    has_neg_or_ambig = bool(AMBIGUOUS_OR_NEG_RE.search(norm))
    has_confirm = bool(CONFIRM_WORDS_RE.search(norm)) and not has_neg_or_ambig

    # Intent detection
    if any(w in lower for w in ("human", "operator", "receptionist", "escalate", "transfer", "billing dispute")):
        intent = "handoff"
    elif any(w in lower for w in ("cancel", "cancelled", "radd")):
        intent = "cancel"
    elif (
        any(w in lower for w in ("reschedule", "postpone", "prepone", "move my", "change my slot", "badalna", "badla", "shift"))
        or (re.search(r"\b(?:move|change)\b", lower) is not None and (appt_m is not None or "appointment" in lower or "slot" in lower))
    ):
        intent = "reschedule"
    elif any(w in lower for w in ("my appointment", "my appointments", "meri appointment", "majhi appointment", "mazhi appointment", "lookup appointment")):
        intent = "list_appointments"
    elif any(
        w in lower
        for w in (
            "book", "slot", "appointment", "schedule", "chahiye", "pahije", "havi", "have", "lagana", "mil sakta", "bhetel",
            "checkup", "consultation", "cleaning",
        )
    ) and not any(q in lower for q in ("policy", "fee", "fees", "cost", "price", "hours", "timing", "fasting", "khana")):
        intent = "book"
    elif is_medical_advice_query(raw) or extract_oov_topics(raw) or any(
        w in lower
        for w in (
            "hour", "hours", "open", "sunday", "address", "location", "parking", "fee", "fees",
            "cost", "price", "fasting", "khana", "chai", "coffee", "water", "policy", "upi",
            "card", "cash", "gst", "insurance", "cashless", "report", "emergency", "108",
            "samay", "kahan", "kothe", "pata", "kitna", "kitni", "kiti", "what", "when", "where", "how",
        )
    ):
        intent = "kb_qa"
    elif phone and pin:
        intent = "verify"
    else:
        intent = "unknown"

    return {
        "raw": raw,
        "normalized": norm,
        "language": detect_language(raw),
        "intent": intent,
        "doctor_id": parse_doctor_id(norm),
        "appointment_id": appt_m.group(1).upper() if appt_m else None,
        "slot_id": slot_m.group(1).upper() if slot_m else None,
        "date_iso": resolve_date_target(norm, available_start_isos or []),
        "time_code": parse_time_code(norm),
        "time_period_codes": parse_time_period_codes(norm),
        "phone": phone,
        "pin": pin,
        "confirmed": has_confirm,
        "explicit_negation": has_neg_or_ambig,
    }
