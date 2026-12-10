from app import deltas, feedback, handover, inventory, journal, observability, policies, release_checks, releases
from app.access import Actor
from app.db import Store
from app.domain.contracts import COMMANDS, DEMOS, OTHER_POLICY, POLICY, PROFILE, RECORDS
from app.errors import BusinessError
from app.jsoncodec import integer, object_value
import platform
from app.mutations import operate
from app.search import live_search


class CatalogService:
    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def seed(self):
        with self.store.transaction(write=True) as db:
            current = releases.active(db)
            if current is not None:
                return {"created": False, **current}
            inventory.ingest(db, [{"id": row["id"], "sequence": 1, "record": row} for row in RECORDS])
            revision = policies.stage(db, POLICY, "seed")["revision"]
            alternate = policies.stage(db, OTHER_POLICY, "seed")["revision"]
            release = releases.publish(db, revision, 0, "seed", "seed")
            journal.append(db, "seed", "seed", release["generation"], {"alternate_revision": alternate})
            return {"created": True, **release}

    def profile(self):
        return {**PROFILE, "operations": COMMANDS, "sample_queries": [item[0] for item in DEMOS]}

    def status(self):
        mode = self.store.check()
        with self.store.transaction() as db:
            release = releases.active(db)
        return {"status": "ok", "python": platform.python_version(), "journal_mode": mode, "generation": release["generation"] if release else 0}

    def info(self, actor):
        actor.require("preview")
        with self.store.transaction() as db:
            return {"current": releases.active(db), "policies": policies.inventory(db),
                    "releases": releases.all_releases(db), "input_high_water": inventory.change_number(db)}

    def search(self, actor, query, observe=False):
        actor.require("search")
        if type(observe) is not bool:
            raise BusinessError("observe must be boolean")
        with self.store.transaction(write=observe) as db:
            result = live_search(db, query, actor)
            if observe:
                result["impression_id"] = feedback.expose(db, actor.name, result["generation"], result)
            return result

    def preview(self, actor, payload):
        actor.require("preview")
        with self.store.transaction() as db:
            return release_checks.preview(db, actor, payload)

    def deltas(self, actor, after=0, ceiling=None, limit=25):
        actor.require("preview")
        with self.store.transaction() as db:
            return deltas.changes_page(db, after, ceiling, limit)

    def events(self, actor, after=0):
        actor.require("audit")
        with self.store.transaction() as db:
            return journal.recent(db, after)

    def measurements(self, actor, generation):
        actor.require("audit")
        with self.store.transaction() as db:
            return observability.measurements(db, generation)

    def add_feedback(self, actor, payload):
        actor.require("feedback")
        with self.store.transaction(write=True) as db:
            return feedback.record(db, actor.name, payload)

    def handover_sheet(self, actor, previous=None, current=None):
        """Read the shift handover sheet (rates, exact delta, dispatch opinion)."""
        actor.require("search")
        with self.store.transaction() as db:
            return handover.build_sheet(db, previous, current)

    # 习惯命名别名
    handover = handover_sheet
    handover_report = handover_sheet
    get_handover = handover_sheet
    read_handover = handover_sheet

    def seed_handover_scenario(self, actor=None, with_third=False):
        with self.store.transaction(write=True) as db:
            result = handover.seed_story(db, with_third=with_third)
            if actor is not None:
                journal.append(db, actor.name, "handover-seed", None, result)
            return result

    seed_handover = seed_handover_scenario

    def register_handover_lookups(self, actor, payload, key=None):
        actor.require("search")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            def apply():
                result = handover.register_lookups(db, body)
                journal.append(db, actor.name, "handover-lookups", None,
                               {"registered": result["registered"], "skipped": result["skipped"]})
                return result
            if key:
                return journal.once(db, actor.name, key, "handover-lookups", body, apply)
            return apply()

    def register_handover_receipt(self, actor, payload, key=None):
        actor.require("search")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            def apply():
                result = handover.register_receipt(db, actor.name, body)
                journal.append(db, actor.name, "handover-receipt", None,
                               {"receipt_id": result.get("receipt", {}).get("receipt_id")
                                if result.get("receipt") else body.get("receipt_id"),
                                "recorded": result["recorded"], "state": result.get("state")})
                return result
            if key:
                return journal.once(db, actor.name, key, "handover-receipt", body, apply)
            return apply()

    def record_handover_intake(self, actor, payload, key=None):
        actor.require("search")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            def apply():
                result = handover.record_intake(db, actor.name, body)
                journal.append(db, actor.name, "handover-seat-intake", None,
                               {"label": result["label"], "recorded": result["recorded"]})
                return result
            if key:
                return journal.once(db, actor.name, key, "handover-intake", body, apply)
            return apply()

    submit_handover_receipt = register_handover_receipt
    record_seat_intake = record_handover_intake
    accept_review_seat = record_handover_intake

    def edit(self, actor, action, body, key):
        if action in {"publish", "rollback"}:
            actor.require("publish")
        elif action == "operate":
            actor.require("workflow")
        elif action.startswith("handover-"):
            actor.require("search")
        else:
            actor.require("edit")
        body = object_value(body)
        with self.store.transaction(write=True) as db:
            def apply():
                if action == "ingest":
                    output = inventory.ingest(db, body.get("events"))
                elif action == "stage":
                    output = policies.stage(db, body.get("policy"), actor.name)
                elif action == "publish":
                    output = release_checks.publish(db, actor, body)
                elif action == "rollback":
                    current = releases.require_generation(db, body.get("expected_generation"))
                    if current is None:
                        raise BusinessError("No publication to roll back")
                    output = releases.publish(db, current["revision"], current["generation"], actor.name,
                                              "rollback", integer(body.get("target_generation"), "target_generation", 1))
                elif action == "operate":
                    output = operate(db, actor, body.get("command"), body.get("payload", {}),
                                     body.get("expected_generation"))
                elif action == "handover-seed":
                    output = handover.seed_story(db, bool(body.get("with_third", False)))
                elif action == "handover-lookups":
                    output = handover.register_lookups(db, body)
                elif action == "handover-receipt":
                    output = handover.register_receipt(db, actor.name, body)
                elif action == "handover-intake":
                    output = handover.record_intake(db, actor.name, body)
                else:
                    raise BusinessError("Unknown change operation")
                current = releases.active(db)
                journal.append(db, actor.name, action, current["generation"] if current else None,
                               {"result": {name: item for name, item in output.items() if name != "response"}})
                return output
            return journal.once(db, actor.name, key, action, body, apply)

    def demo(self):
        self.seed()
        actor = Actor("demo-viewer", "viewer")
        examples = []
        for query, expected in DEMOS:
            result = self.search(actor, query)
            actual = result["items"][0]["id"] if result["items"] else None
            examples.append({"query": query, "expected": expected, "actual": actual,
                             "pass": actual == expected, "generation": result["generation"]})
        return {"project": PROFILE["title"], "examples": examples,
                "passed": sum(example["pass"] for example in examples)}
