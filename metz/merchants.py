"""Merchant normalization and a small merchant knowledge base.

Bank descriptions are noisy ("POS PURCHASE SQ *EMBER COFFEE #221 TORONTO ON").
We normalize them to a stable merchant key so rules, memory (approved decisions)
and receipt matching all operate on the same identity.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_PREFIXES = [
    r"POS PURCHASE", r"POS", r"DEBIT CARD PURCHASE", r"CARD PURCHASE", r"PURCHASE", r"VISA DEBIT",
    r"INTERAC PURCHASE", r"INTERAC", r"PRE-?AUTHORI[SZ]ED DEBIT", r"PREAUTH(?:ORIZED)?", r"PAD",
    r"ONLINE BILL PAYMENT", r"BILL PAYMENT", r"BILL PMT", r"MISC PAYMENT", r"CHECKCARD", r"CHECK CARD",
    r"RECURRING", r"ACH DEBIT", r"ACH CREDIT", r"EFT", r"WWW\.", r"SQ ?\*", r"TST ?\*", r"SP ?\*",
    r"PAYPAL ?\*", r"PP ?\*", r"IC ?\*", r"DD ?\*",
]
_PREFIX_RE = re.compile(r"^(?:" + "|".join(_PREFIXES) + r")\s*[-:]?\s*")
_CITIES = {
    "TORONTO", "VANCOUVER", "MONTREAL", "CALGARY", "EDMONTON", "OTTAWA", "MISSISSAUGA", "WINNIPEG",
    "HALIFAX", "VICTORIA", "BRAMPTON", "MARKHAM", "HAMILTON", "LONDON", "KITCHENER", "WATERLOO",
    "SURREY", "BURNABY", "QUEBEC", "LAVAL", "REGINA", "SASKATOON", "NEW YORK", "SEATTLE", "CHICAGO",
}
_REGIONS = {
    "ON", "BC", "AB", "QC", "NS", "NB", "NL", "PE", "MB", "SK", "YT", "NT", "NU", "CA", "CAN", "US", "USA",
    "NY", "WA", "CO", "COM", "INC", "LTD", "LLC", "CORP",
}


def normalize(description: str) -> tuple[str, str]:
    """Return (display_name, key). Key is the stable identity used by memory and matching."""
    s = (description or "").upper()
    s = re.sub(r"[^A-Z0-9&*#./' -]", " ", s)
    for _ in range(3):
        s2 = _PREFIX_RE.sub("", s.strip())
        if s2 == s.strip():
            break
        s = s2
    s = re.sub(r"\b(?:X{2,}|\*{2,})\d{2,4}\b", " ", s)
    s = re.sub(r"#\s?\d+", " ", s)
    s = re.sub(r"\b[A-Z]*\d[A-Z0-9]*\b", " ", s)  # tokens containing digits: refs, store ids
    s = re.sub(r"[*#./]+", " ", s)
    s = re.sub(r"\s+-\s+|\s+-$|^-\s+", " ", s)
    tokens = [t for t in s.split() if t not in {"-", "'"}]
    while tokens and (tokens[-1] in _REGIONS or tokens[-1] in _CITIES):
        tokens.pop()
    if not tokens:
        tokens = (description or "?").upper().split()[:2]
    # person-to-person transfers: the payee name is the identity, keep it whole
    width = 5 if re.match(r"^(E-?TRANSFER|INTERAC|EMT|ZELLE|VENMO|WIRE)$", tokens[0]) else 3
    key = " ".join(tokens[:width])
    display = " ".join(tokens[:5]).title()
    return display, key


def similarity(a: str, b: str) -> float:
    """Fuzzy similarity of two merchant names (0..1), token-aware."""
    a_n, b_n = normalize(a)[1], normalize(b)[1]
    if not a_n or not b_n:
        return 0.0
    ta, tb = set(a_n.split()), set(b_n.split())
    jacc = len(ta & tb) / max(1, len(ta | tb))
    seq = SequenceMatcher(None, a_n, b_n).ratio()
    first = 1.0 if a_n.split()[0] == b_n.split()[0] else 0.0
    return round(max(jacc, seq * 0.9, first * 0.85), 3)


# (pattern on raw uppercase description, canonical name, category)
KNOWLEDGE_BASE: list[tuple[re.Pattern, str, str]] = [
    (re.compile(p), name, cat)
    for p, name, cat in [
        (r"SYSCO", "Sysco", "food_supplier"),
        (r"GORDON FOOD|\bGFS\b", "Gordon Food Service", "food_supplier"),
        (r"RESTAURANT DEPOT|CHEF'?S WAREHOUSE|FLANAGAN FOOD", "Foodservice distributor", "food_supplier"),
        (r"\bDAIRY\b|SAPUTO|AGROPUR|PRODUCE|BAKERY SUPPLY|MEATS?\b", "Food supplier", "food_supplier"),
        (r"COFFEE ROAST|ROASTERS|ROASTING CO", "Coffee roaster", "coffee_supplier"),
        (r"ULINE|PACKAGING|ECO-?PRODUCTS|DISPOSABLES", "Packaging supplier", "packaging"),
        (r"COSTCO|WAL-?MART|SUPERSTORE|LOBLAWS|NO FRILLS|SAM'?S CLUB|\bTARGET\b|CANADIAN TIRE|AMZN|AMAZON(?! WEB)|DOLLARAMA|SHOPPERS DRUG|LONDON DRUGS|WHOLESALE CLUB", "Multi-category retailer", "multi_category"),
        (r"HOME DEPOT|\bRONA\b|LOWE'?S|HOME HARDWARE|PRINCESS AUTO|KENT BUILDING|LUMBER", "Building supply", "hardware"),
        (r"SUNBELT|UNITED RENTALS|HERC RENTALS|EQUIPMENT RENTAL|TOOL RENTAL|NATIONAL EQUIPMENT", "Equipment rental", "equipment_rental"),
        (r"\bWSIB\b|WORKSAFE|\bWCB\b|CNESST|WORKERS'? COMP", "Workers' compensation board", "workers_comp"),
        (r"WEWORK|REGUS|\bIWG\b|COWORK|INDUSTRIOUS", "Coworking / office space", "rent"),
        (r"UPWORK|FIVERR|TOPTAL|FREELANCER\.COM", "Freelance marketplace", "subcontractors"),
        (r"\bSHELL\b|ESSO|PETRO-?CAN|HUSKY|ULTRAMAR|PIONEER|CHEVRON|SUNOCO|\bMOBIL\b|IRVING OIL|FAS GAS", "Fuel", "fuel"),
        (r"UBER \*?TRIP|UBER TRIP|\bLYFT\b|\bTAXI\b", "Ride share / taxi", "rideshare"),
        (r"AIR CANADA|WESTJET|PORTER AIR|FLAIR AIR|DELTA AIR|UNITED AIR|AMERICAN AIR|VIA RAIL|MARRIOTT|HILTON|HYATT|AIRBNB|BEST WESTERN|EXPEDIA|BOOKING\.COM", "Travel", "travel"),
        (r"ROGERS|BELL CANADA|BELL MOBILITY|\bTELUS\b|\bSHAW\b|FREEDOM MOBILE|\bFIDO\b|KOODO|VIRGIN PLUS|COGECO|VIDEOTRON|VERIZON|AT&T|T-MOBILE|COMCAST|XFINITY", "Telecom", "telecom"),
        (r"HYDRO|ENBRIDGE|FORTIS|EPCOR|ENMAX|\bATCO\b|UNION GAS|CON ED|PG&E|DUKE ENERGY|UTILIT", "Utility", "utilities"),
        (r"INTUIT|QBOOKS|QUICKBOOKS|\bXERO\b|FRESHBOOKS|WAVE FINANCIAL", "Accounting software", "software"),
        (r"ADOBE|MICROSOFT|MSFT|GOOGLE \*?(?:GSUITE|WORKSPACE|CLOUD|STORAGE)|\bZOOM\b|SLACK|DROPBOX|NOTION|FIGMA|GITHUB|ATLASSIAN|CANVA|MAILCHIMP|HUBSPOT|7SHIFTS|HOMEBASE|OPENTABLE|AMAZON WEB SERVICES|\bAWS\b|DIGITALOCEAN|GODADDY|SQUARESPACE|\bWIX\b", "Software / SaaS", "software"),
        (r"GOOGLE \*?ADS|FACEBK|FACEBOOK ADS|META ADS|META PLATFORMS|INSTAGRAM ADS|YELP ADS|LINKEDIN ADS|TIKTOK ADS", "Advertising platform", "advertising"),
        (r"CANADA POST|POSTES CANADA|\bUSPS\b|FEDEX|\bUPS\b|PUROLATOR|\bDHL\b|SHIPPO|CANPAR", "Shipping / postage", "shipping"),
        (r"STAPLES|BUREAU EN GROS|OFFICE DEPOT|GRAND & TOY", "Office supplies", "office_supply"),
        (r"TIM HORTONS|STARBUCKS|MCDONALD|SUBWAY|A&W|WENDY'?S|DOMINO|PIZZA|RESTAURANT|BISTRO|SUSHI|BAR & GRILL|\bPUB\b|DOORDASH \*|UBER \*?EATS ORDER", "Restaurant", "meals"),
        (r"NETFLIX|SPOTIFY|DISNEY|CRAVE|APPLE MUSIC|YOUTUBE PREMIUM|PRIME VIDEO|XBOX|PLAYSTATION|STEAM GAMES|NINTENDO", "Streaming / entertainment", "personal_entertainment"),
        (r"INSURANCE|\bINTACT\b|AVIVA|WAWANESA|ZENSURANCE|HISCOX|STATE FARM|ALLSTATE|CO-OPERATORS", "Insurance", "insurance"),
        (r"\bLLP\b|LAW OFFICE|LAWYER|BARRISTER|NOTARY|\bCPA\b|CHARTERED ACCOUNTANT|BOOKKEEPING", "Professional services", "professional"),
        (r"EQUIPMENT|RESTAURANT SUPPLY|ESPRESSO|LA MARZOCCO|HOBART|APPLE STORE|\bDELL\b|LENOVO|BEST BUY", "Equipment vendor", "equipment"),
        (r"CINTAS|ALSCO|UNIFIRST|JANITORIAL|CLEANING", "Cleaning / linen", "cleaning"),
        (r"CITY OF|MUNICIPAL|LICEN[CS]E|PERMIT|CHAMBER OF COMMERCE", "Licences & permits", "licenses"),
    ]
]


def lookup(description: str) -> tuple[str, str] | None:
    """Return (canonical name, category) if the merchant is in the knowledge base."""
    up = (description or "").upper()
    for pat, name, cat in KNOWLEDGE_BASE:
        if pat.search(up):
            return name, cat
    return None
