from unittest import TestCase

from app.domain.contracts import DEMOS, MAIN, POLICY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


ACTOR = {"actor": "journal-editor", "role": "publisher", "generation": 1}
PUBLISH = {"article": "WT-500", "revision": 1, "notice_id": "NT-509", "notice_type": "retraction",
           "location": "17.4:R9", "explanation": "Withdrawn after correction review"}


def updated(changes):
    merged = {row["id"]: row for row in RECORDS}
    merged.update({row["id"]: row for row in changes})
    return list(merged.values())


class JournalTests(TestCase):
    def test_seed_search(self):
        for query, expected in DEMOS:
            self.assertEqual(next((row["id"] for row in evaluate(query, RECORDS, POLICY, ACTOR)["items"]), None), expected)

    def test_retraction_replaces_content_with_notice(self):
        release = apply("publish_editorial_notice", PUBLISH, RECORDS, POLICY, ACTOR)
        result = evaluate(MAIN, updated(release["changes"]), POLICY, ACTOR)["items"][0]
        self.assertEqual(result["id"], "NT-509")
        self.assertEqual(result["article_id"], "WT-500")
        self.assertEqual(release["changes"][1]["supersedes"], "NT-501")

    def test_active_erratum_link_reports_document_revision(self):
        result = evaluate({"text": "NT-501"}, RECORDS, POLICY, ACTOR)["items"][0]
        self.assertEqual(result["article_revision"], 1)
        self.assertEqual(result["location"], "17.3:E5")

    def test_pointer_update_removes_old_citation(self):
        payload = {**PUBLISH, "notice_id": "NT-501", "location": "17.3:E6"}
        change = apply("replace_editorial_pointer", payload, RECORDS, POLICY, ACTOR)
        self.assertEqual(change["changes"][0]["past_locations"], ["17.3:E5"])
        result = evaluate({"text": "NT-501", "citation": "NT-501:1"}, updated(change["changes"]), POLICY, ACTOR)
        self.assertFalse(result["items"])

    def test_cross_article_notice_is_quarantined(self):
        rows = updated([{**RECORDS[-1], "article": "WT-510"}])
        result = evaluate({"text": "silicate"}, rows, POLICY, ACTOR)
        self.assertEqual(result["quarantined"], 1)
        self.assertFalse(result["items"])

    def test_exact_unknown_doi_does_not_match_another_article(self):
        result = evaluate({"text": "doi:10.8811/gr.599"}, RECORDS, POLICY, ACTOR)
        self.assertFalse(result["items"])

    def test_repeat_notice_identifier_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "new notice"):
            apply("publish_editorial_notice", {**PUBLISH, "notice_id": "NT-501"}, RECORDS, POLICY, ACTOR)

    def test_terminal_retraction_cannot_be_superseded_by_erratum(self):
        rows = updated(apply("publish_editorial_notice", PUBLISH, RECORDS, POLICY, ACTOR)["changes"])
        with self.assertRaisesRegex(ValueError, "cannot be changed"):
            apply("publish_editorial_notice", {**PUBLISH, "revision": 2, "notice_id": "NT-590", "notice_type": "erratum"}, rows, POLICY, ACTOR)

    def test_damaged_issue_filter_rejected(self):
        with self.assertRaisesRegex(ValueError, "year"):
            evaluate({"text": "river", "year": "tomorrow"}, RECORDS, POLICY, ACTOR)
