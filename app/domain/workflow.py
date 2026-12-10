from .editorial import NOTICE_ID, SECTION, notice_chain


def bounded_text(value, lower, upper, name):
    if not isinstance(value, str) or not lower <= len(value.strip()) <= upper:
        raise ValueError(f"invalid {name}")
    return value.strip()


def apply(command, payload, records, policy, context):
    if context["role"] != "publisher":
        raise ValueError("editorial publisher required")
    by_id = {row["id"]: row for row in records}
    key = payload.get("article")
    revision = payload.get("revision")
    article = by_id.get(key)
    if article is None or article.get("kind") != "article" or type(revision) is not int or article["revision"] != revision:
        raise ValueError("stale or unknown article revision")
    parent = notice_chain(article, by_id)
    locator = payload.get("location")
    if not isinstance(locator, str) or not SECTION.fullmatch(locator):
        raise ValueError("missing journal issue locator")
    reason = bounded_text(payload.get("explanation"), 10, 300, "editorial explanation")
    if command == "replace_editorial_pointer":
        if not parent or parent["id"] != payload.get("notice_id") or parent["location"] == locator:
            raise ValueError("replace only the current notice with a new locator")
        history = [*parent.get("past_locations", []), parent["location"]]
        amended = {**parent, "location": locator, "explanation": reason, "edition": parent.get("edition", 1) + 1,
                   "past_locations": history, "published_generation": context["generation"] + 1}
        return {"changes": [amended], "response": {"article": key, "notice": parent["id"], "edition": amended["edition"]}}
    if command != "publish_editorial_notice":
        raise ValueError("unknown editorial command")
    notice_id = payload.get("notice_id")
    if not isinstance(notice_id, str) or not NOTICE_ID.fullmatch(notice_id) or notice_id in by_id:
        raise ValueError("supply new notice identifier")
    decision = payload.get("notice_type")
    if article["state"] != "active" or decision not in ("erratum", "retraction"):
        raise ValueError("retracted article cannot be changed by a new erratum")
    new_notice = {"id": notice_id, "kind": "notice", "article": key, "article_revision": revision + 1, "edition": 1,
                  "supersedes": parent["id"] if parent else None, "notice_type": decision, "location": locator,
                  "explanation": reason, "published_generation": context["generation"] + 1}
    new_article = {**article, "revision": revision + 1, "notices": [*article["notices"], notice_id],
                   "state": "retracted" if decision == "retraction" else "active"}
    return {"changes": [new_article, new_notice], "response": {"article": key, "notice": notice_id, "state": new_article["state"]}}
