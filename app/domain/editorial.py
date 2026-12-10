from collections import Counter
import re
from unicodedata import normalize


DOI = re.compile(r"10\.\d{4,9}/[-._a-z0-9/()]+", re.I)
NOTICE_ID = re.compile(r"NT-[0-9]{3,10}")
SECTION = re.compile(r"[A-Za-z0-9.:-]{3,30}")


def phrase(value, limit=240):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("query needs short text")
    return normalize("NFKC", value).strip().casefold()


def words(value):
    return re.findall(r"[^\W_]+", phrase(value))


def normalize_doi(text):
    for prefix in ("https://doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text if DOI.fullmatch(text) else None


def notice_chain(document, by_id):
    ids = document.get("notices")
    if not isinstance(ids, list) or any(not isinstance(key, str) or not NOTICE_ID.fullmatch(key) for key in ids):
        raise ValueError("invalid editorial chain")
    if len(ids) != len(set(ids)):
        raise ValueError("an editorial notice cannot repeat in a chain")
    previous, latest = -1, None
    for key in ids:
        row = by_id.get(key)
        if row is None or row.get("kind") != "notice" or row.get("article") != document["id"]:
            raise ValueError("notice missing or attached to a different article")
        revision = row.get("article_revision")
        if type(revision) is not int or not previous < revision <= document["revision"]:
            raise ValueError("notice chain has nonmonotonic revisions")
        if row.get("supersedes") != latest or row.get("notice_type") not in ("erratum", "retraction"):
            raise ValueError("invalid editorial predecessor")
        previous, latest = revision, key
    return by_id[latest] if latest is not None else None


def weighted_terms(row):
    tags = row.get("keywords")
    if not isinstance(tags, list) or len(tags) > 24:
        raise ValueError("invalid article keywords")
    counter = Counter(words(row["title"]))
    for tag in tags:
        counter.update(words(tag))
    return counter


def cite(document, notice):
    if notice:
        return {"id": notice["id"], "article_id": document["id"], "doi": document["doi"],
                "location": notice["location"], "explanation": notice["explanation"],
                "edition": notice.get("edition", 1), "citation": f"{notice['id']}:{notice.get('edition', 1)}",
                "editorial_status": document["state"], "notice_type": notice["notice_type"],
                "article_revision": document["revision"]}
    return {"id": document["id"], "doi": document["doi"], "title": document["title"], "issue": document["issue"],
            "editorial_status": document["state"], "article_revision": document["revision"]}
