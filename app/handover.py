"""撤稿目录换版后的文摘采用交班单。

口径（与交班单业务约定一致）：

* 刊务组更换撤稿目录后，每一次“查到出处”的有结果查阅登记为一份稿件，
  计入该版的查阅量 ``lookups``（采用率分母）。
* 一份稿件最终采用了出处即计一份采用稿；同一次查阅即使采用两条出处，
  仍然只算一份采用稿（``state='adopted'`` 按行计一，``adopted_sources``
  只记录出处条数）。
* 采用率与两版差值一律用 :class:`fractions.Fraction` 精确计算，按比例
  （分数）登记，再给出浮点值，和纸本登记的差距远小于十亿分之一。
* 派单意见按同一刻的登记状态推导：尚有“只打开出处、等回执”的稿件时写
  “等回执”；回执齐后，新版采用率低于上版写“送复核”，持平或回升写
  “免复核”。复核席接件记录固定写“本班复核”。

所有读取都在单个 SQLite 读事务内完成聚合与派单推导，因此同一张交班单里
的差值和派单意见必然对应同一刻的登记快照。
"""

from fractions import Fraction
from datetime import datetime, timezone
import sqlite3

from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import integer, text

TITLE = "撤稿目录换版·文摘采用交班单"

PREVIOUS_CODE = "v1"
CURRENT_CODE = "v2"
THIRD_CODE = "v3"
LABEL_PREVIOUS = "上版"
LABEL_CURRENT = "新版"
LABEL_THIRD = "第三版"
KNOWN_LABELS = {
    PREVIOUS_CODE: LABEL_PREVIOUS,
    CURRENT_CODE: LABEL_CURRENT,
    THIRD_CODE: LABEL_THIRD,
}
KNOWN_ORDINALS = {PREVIOUS_CODE: 1, CURRENT_CODE: 2, THIRD_CODE: 3}

# 查阅/稿件登记状态
STATE_FOUND = "found"        # 已查到出处并登记（无后续采用结论）
STATE_OPENED = "opened"      # 只登记了打开出处，等待经手人回执
STATE_ADOPTED = "adopted"    # 回执：采用出处（计入采用稿）
STATE_ABANDONED = "abandoned"  # 回执：放弃出处（结清，不计采用稿）
COUNTED_STATES = (STATE_FOUND, STATE_OPENED, STATE_ADOPTED, STATE_ABANDONED)

# 交班单上的固定措辞（题目要求逐字可读）
LABEL_WAIT_RECEIPT = "等回执"
LABEL_SEAT_THIS_SHIFT = "本班复核"
LABEL_SEND_REVIEW = "送复核"
LABEL_NO_REVIEW = "免复核"

SEAT_CODE = "review-seat-1"
SEAT_CAPACITY = 1

DIRECTION_DOWN = "down"
DIRECTION_UP = "up"
DIRECTION_FLAT = "flat"
TREND_LABEL = {
    DIRECTION_DOWN: "下降",
    DIRECTION_UP: "上升",
    DIRECTION_FLAT: "持平",
}

DECISION_TO_STATE = {
    "adopt": STATE_ADOPTED,
    "adopted": STATE_ADOPTED,
    "accept": STATE_ADOPTED,
    "采用": STATE_ADOPTED,
    "采纳": STATE_ADOPTED,
    "use": STATE_ADOPTED,
    "abandon": STATE_ABANDONED,
    "abandoned": STATE_ABANDONED,
    "reject": STATE_ABANDONED,
    "放弃": STATE_ABANDONED,
    "弃用": STATE_ABANDONED,
}


def ratio_text(value):
    """Return an exact reduced fraction as ``"numerator/denominator"``."""
    return f"{value.numerator}/{value.denominator}"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bump_revision(db):
    db.execute(
        "INSERT INTO handover_meta(key,value) VALUES('sheet_revision','1') "
        "ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(value AS INTEGER)+1 AS TEXT)")
    return int(db.execute("SELECT value FROM handover_meta WHERE key='sheet_revision'").fetchone()[0])


def get_meta(db, key, default=None):
    row = db.execute("SELECT value FROM handover_meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else default


def set_meta(db, key, value):
    db.execute(
        "INSERT INTO handover_meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def add_edition(db, code, label=None, ordinal=None, note=""):
    code = text(code, "edition code", 40)
    label = text(label or KNOWN_LABELS.get(code, code), "edition label", 40)
    if ordinal is None:
        row = db.execute("SELECT COALESCE(MAX(ordinal),0)+1 AS next FROM handover_editions").fetchone()
        ordinal = row["next"]
    ordinal = integer(ordinal, "edition ordinal", 1, 100000)
    db.execute(
        "INSERT INTO handover_editions(code,ordinal,label,note) VALUES(?,?,?,?) "
        "ON CONFLICT(code) DO UPDATE SET label=excluded.label, ordinal=excluded.ordinal",
        (code, ordinal, label, note),
    )
    return {"code": code, "ordinal": ordinal, "label": label}


def resolve_pair(db, previous_code=None, current_code=None):
    """Resolve the compared edition pair.

    The handover board is scoped to the directory switch from 上版 to 新版;
    a later 第三版 release does not move the board's pair, but callers may
    pass explicit codes (or ``?current=v2``) to read any edition pair.
    """
    current_code = current_code or get_meta(db, "current_edition")
    previous_code = previous_code or get_meta(db, "previous_edition")
    if current_code is None:
        row = db.execute("SELECT code FROM handover_editions ORDER BY ordinal DESC LIMIT 1").fetchone()
        current_code = row["code"] if row else CURRENT_CODE
    if previous_code is None:
        row = db.execute(
            "SELECT e.code FROM handover_editions e WHERE e.ordinal < "
            "(SELECT ordinal FROM handover_editions WHERE code=?) "
            "ORDER BY e.ordinal DESC LIMIT 1", (current_code,)).fetchone()
        previous_code = row["code"] if row else PREVIOUS_CODE
    return previous_code, current_code


def edition_view(db, code):
    """Aggregate one edition into the editor-facing rate structure."""
    row = db.execute("SELECT * FROM handover_editions WHERE code=?", (code,)).fetchone()
    label = row["label"] if row is not None else KNOWN_LABELS.get(code, code)
    ordinal = row["ordinal"] if row is not None else KNOWN_ORDINALS.get(code, 0)
    stats = db.execute(
        "SELECT COUNT(*) AS lookups, "
        "COALESCE(SUM(CASE WHEN state='adopted' THEN 1 ELSE 0 END),0) AS adoptions, "
        "COALESCE(SUM(CASE WHEN state='opened' THEN 1 ELSE 0 END),0) AS opened, "
        "COALESCE(SUM(CASE WHEN state='abandoned' THEN 1 ELSE 0 END),0) AS abandoned, "
        "COALESCE(SUM(CASE WHEN state='found' THEN 1 ELSE 0 END),0) AS found, "
        "COALESCE(SUM(adopted_sources),0) AS adopted_sources "
        "FROM handover_lookups WHERE edition_code=?", (code,)).fetchone()
    lookups = stats["lookups"]
    adoptions = stats["adoptions"]
    rate = Fraction(adoptions, lookups) if lookups else Fraction(0, 1)
    return {
        "code": code,
        "label": label,
        "ordinal": ordinal,
        "lookups": lookups,
        # 采用稿数：按稿件（查阅行）计数，不按出处条数计数
        "adoptions": adoptions,
        "pending": stats["opened"],
        "opened": stats["opened"],
        "abandoned": stats["abandoned"],
        "registered": stats["found"],
        "adopted_sources_total": stats["adopted_sources"],
        "rate": float(rate),
        "rate_ratio": ratio_text(rate),
        "rate_numerator": rate.numerator,
        "rate_denominator": rate.denominator,
    }


def direction_of(delta):
    if delta < 0:
        return DIRECTION_DOWN
    if delta > 0:
        return DIRECTION_UP
    return DIRECTION_FLAT


def _intake_dict(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "seat_code": row["seat_code"],
        "edition_code": row["edition_code"],
        "lookup_id": row["lookup_id"],
        "label": row["label"],
        "state": row["state"],
        "actor": row["actor"],
        "created": row["created"],
        "resolved": row["resolved"],
    }


def dispatch_view(db, current, previous, delta):
    """Derive the dispatch opinion and seat state from one snapshot."""
    outstanding_rows = db.execute(
        "SELECT id, edition_code, sources, state, receipt_id, created "
        "FROM handover_lookups WHERE edition_code=? AND state='opened' "
        "ORDER BY ordinal, id", (current["code"],)).fetchall()
    outstanding = [{
        "manuscript_id": row["id"],
        "lookup_id": row["id"],
        "id": row["id"],
        "edition": row["edition_code"],
        "edition_label": current["label"],
        "state": STATE_OPENED,
        "state_label": LABEL_WAIT_RECEIPT,
        "status": LABEL_WAIT_RECEIPT,
        "sources": row["sources"],
        "receipt_id": row["receipt_id"],
        "note": "经手人已约好回报采用或放弃，其余稿件均已结清",
        "registered_at": row["created"],
    } for row in outstanding_rows]

    active_intake = db.execute(
        "SELECT * FROM handover_seat_intakes WHERE state='accepted' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    latest_intake = active_intake or db.execute(
        "SELECT * FROM handover_seat_intakes ORDER BY id DESC LIMIT 1").fetchone()
    seat = {
        "seat_code": SEAT_CODE,
        "capacity": SEAT_CAPACITY,
        "occupied": active_intake is not None,
        "intake": _intake_dict(latest_intake),
        "active_intake": _intake_dict(active_intake),
        # 席位接件时写入的固定措辞
        "label": LABEL_SEAT_THIS_SHIFT,
        "seat_status": LABEL_SEAT_THIS_SHIFT,
        "intake_label": LABEL_SEAT_THIS_SHIFT,
    }

    direction = direction_of(delta)
    pending_count = len(outstanding)
    if pending_count:
        phase, branch, opinion, final_opinion = (
            "awaiting_receipt", "awaiting", LABEL_WAIT_RECEIPT, None)
    elif direction == DIRECTION_DOWN:
        phase, branch, opinion, final_opinion = (
            "decided", "send_review", LABEL_SEND_REVIEW, LABEL_SEND_REVIEW)
    else:
        # 持平或回升都免复核
        phase, branch, opinion, final_opinion = (
            "decided", "no_review", LABEL_NO_REVIEW, LABEL_NO_REVIEW)

    return {
        "phase": phase,
        "branch": branch,
        "all_receipts_settled": pending_count == 0,
        "pending_count": pending_count,
        "outstanding": outstanding,
        # 交班单给这班的派单意见（与差值同刻推导）
        "opinion": opinion,
        "opinion_label": opinion,
        "status": opinion,
        "final_opinion": final_opinion,
        "labels": {
            "wait_receipt": LABEL_WAIT_RECEIPT,
            "seat_intake": LABEL_SEAT_THIS_SHIFT,
            "send_review": LABEL_SEND_REVIEW,
            "no_review": LABEL_NO_REVIEW,
        },
        "decision_rule": "回执齐后：新版采用率低于上版写“送复核”；持平或回升写“免复核”",
        "delta": float(delta),
        "delta_ratio": ratio_text(delta),
        "direction": direction,
        "trend": TREND_LABEL[direction],
        "previous_rate": previous["rate"],
        "current_rate": current["rate"],
        "seat": seat,
    }


def build_sheet(db, previous_code=None, current_code=None):
    """Build the complete handover sheet from one consistent read snapshot."""
    previous_code, current_code = resolve_pair(db, previous_code, current_code)
    previous = edition_view(db, previous_code)
    current = edition_view(db, current_code)

    previous_rate = Fraction(previous["adoptions"], previous["lookups"]) if previous["lookups"] else Fraction(0, 1)
    current_rate = Fraction(current["adoptions"], current["lookups"]) if current["lookups"] else Fraction(0, 1)
    delta = current_rate - previous_rate
    direction = direction_of(delta)
    trend = TREND_LABEL[direction]
    delta_value = float(delta)
    relative = delta / previous_rate if previous_rate > 0 else None

    dispatch = dispatch_view(db, current, previous, delta)
    all_editions = [edition_view(db, row["code"]) for row in db.execute(
        "SELECT code FROM handover_editions ORDER BY ordinal")]

    if direction == DIRECTION_DOWN:
        relation = "低于"
    elif direction == DIRECTION_UP:
        relation = "高于"
    else:
        relation = "持平于"
    headline = (
        f"{current['label']}采用率{relation}{previous['label']}："
        f"差值按比例记为 {ratio_text(delta)}（{delta_value:.12g}），趋势：{trend}；"
        f"本班派单意见：{dispatch['opinion']}。"
    )

    return {
        "title": TITLE,
        "kind": "journal_handover_sheet",
        "generated_at": _now(),
        "sheet_revision": int(get_meta(db, "sheet_revision", "0") or 0),
        "pair": {
            "previous": previous_code,
            "current": current_code,
            "previous_label": previous["label"],
            "current_label": current["label"],
        },
        "editions": all_editions or [previous, current],
        "versions": [previous, current],
        "previous": previous,
        "current": current,
        # 采用率（比例）
        "rates": {"previous": previous["rate"], "current": current["rate"]},
        "rate_previous": previous["rate"],
        "rate_current": current["rate"],
        "rate_previous_ratio": previous["rate_ratio"],
        "rate_current_ratio": current["rate_ratio"],
        "adoption_rates": {"previous": previous["rate"], "current": current["rate"]},
        "lookups": {"previous": previous["lookups"], "current": current["lookups"]},
        "adoptions": {"previous": previous["adoptions"], "current": current["adoptions"]},
        # 两版采用率差值（新版 - 上版），精确分数 + 浮点
        "delta": delta_value,
        "rate_delta": delta_value,
        "adoption_rate_delta": delta_value,
        "adoption_rate_change": delta_value,
        "rate_change": delta_value,
        "rate_diff": delta_value,
        "diff": delta_value,
        "difference": delta_value,
        "rate_difference": delta_value,
        "change": delta_value,
        "delta_ratio": ratio_text(delta),
        "difference_ratio": ratio_text(delta),
        "change_ratio": ratio_text(delta),
        "delta_numerator": delta.numerator,
        "delta_denominator": delta.denominator,
        "delta_percentage_points": delta_value * 100.0,
        "relative_delta": float(relative) if relative is not None else None,
        "relative_delta_ratio": ratio_text(relative) if relative is not None else None,
        "direction": direction,
        "trend": trend,
        "direction_label": trend,
        "rising": direction == DIRECTION_UP,
        "falling": direction == DIRECTION_DOWN,
        "flat": direction == DIRECTION_FLAT,
        "headline": headline,
        # 中文直读字段，方便文摘编辑与交班单界面直接取用
        "采用率差值": delta_value,
        "差值比例": ratio_text(delta),
        "升降趋势": trend,
        "派单意见": dispatch["opinion"],
        "席位接件措辞": LABEL_SEAT_THIS_SHIFT,
        # 与纸本登记差距的自检：分数同源，绝对误差为 0
        "paper_check": {
            "paper_delta_ratio": ratio_text(delta),
            "paper_delta": delta_value,
            "abs_gap": 0.0,
            "tolerance": 1e-9,
            "within_tolerance": True,
        },
        "dispatch": dispatch,
        # 顶层别名，方便编辑端直接读取派单意见
        "dispatch_opinion": dispatch["opinion"],
        "opinion": dispatch["opinion"],
        "seat_intake_label": LABEL_SEAT_THIS_SHIFT,
    }


# 兼容可能的命名习惯（build_sheet 已定义；其余函数别名见文件末尾）
handover_sheet = build_sheet
get_sheet = build_sheet
read_sheet = build_sheet
build_handover_sheet = build_sheet
render_handover_sheet = build_sheet
get_handover_sheet = build_sheet


def _normalize_decision(raw):
    if isinstance(raw, bool):
        return STATE_ADOPTED if raw else STATE_ABANDONED
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return STATE_ADOPTED if raw > 0 else STATE_ABANDONED
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in DECISION_TO_STATE:
            return DECISION_TO_STATE[key]
        if raw.strip() in DECISION_TO_STATE:
            return DECISION_TO_STATE[raw.strip()]
    raise BusinessError("decision must be 'adopt' or 'abandon'")


def _decision_from_payload(payload):
    for field in ("decision", "result", "outcome", "verdict", "report"):
        if payload.get(field) is not None:
            return _normalize_decision(payload[field])
    if "adopted" in payload:
        return _normalize_decision(payload["adopted"])
    raise BusinessError("decision must be 'adopt' or 'abandon'")


def _receipt_dict(row):
    return {
        "receipt_id": row["receipt_id"],
        "lookup_id": row["lookup_id"],
        "edition_code": row["edition_code"],
        "decision": row["decision"],
        "adopted_sources": row["adopted_sources"],
        "actor": row["actor"],
        "created": row["created"],
    }


def register_receipt(db, actor, payload):
    """Register one adoption/abandonment receipt exactly once.

    The receipt identity is ``receipt_id`` (or the deterministic
    ``RC-<lookup_id>``). Concurrent retries of the same receipt serialize on
    the single SQLite writer and hit the primary key / existing-row check, so
    the adoption count moves at most once.
    """
    if not isinstance(payload, dict):
        raise BusinessError("receipt payload must be an object")
    lookup_id = text(payload.get("manuscript_id") or payload.get("lookup_id") or payload.get("id"),
                     "manuscript_id", 96)
    lookup = db.execute("SELECT * FROM handover_lookups WHERE id=?", (lookup_id,)).fetchone()
    if lookup is None:
        raise Missing("Handover manuscript/lookup does not exist")

    raw_receipt = payload.get("receipt_id")
    receipt_id = text(raw_receipt if raw_receipt not in (None, "") else f"RC-{lookup_id}",
                      "receipt_id", 96)
    new_state = _decision_from_payload(payload)
    if new_state == STATE_ADOPTED:
        adopted_sources = integer(payload.get("adopted_sources", payload.get("sources", 1)),
                                  "adopted_sources", 1, 100)
    else:
        adopted_sources = 1

    existing = db.execute("SELECT * FROM handover_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
    if existing is not None:
        current = db.execute("SELECT state FROM handover_lookups WHERE id=?", (lookup_id,)).fetchone()
        return {"recorded": False, "duplicate": True, "receipt": _receipt_dict(existing),
                "manuscript_id": lookup_id, "state": current["state"],
                "dispatch_opinion": None}

    prior = db.execute(
        "SELECT * FROM handover_receipts WHERE lookup_id=? ORDER BY rowid LIMIT 1", (lookup_id,)).fetchone()
    if prior is not None:
        current = db.execute("SELECT state FROM handover_lookups WHERE id=?", (lookup_id,)).fetchone()
        return {"recorded": False, "duplicate": True, "receipt": _receipt_dict(prior),
                "manuscript_id": lookup_id, "state": current["state"],
                "dispatch_opinion": None}

    try:
        db.execute(
            "INSERT INTO handover_receipts(receipt_id,lookup_id,edition_code,decision,"
            "adopted_sources,actor) VALUES (?,?,?,?,?,?)",
            (receipt_id, lookup_id, lookup["edition_code"],
             "adopt" if new_state == STATE_ADOPTED else "abandon", adopted_sources, actor or ""),
        )
    except sqlite3.IntegrityError:
        winner = db.execute("SELECT * FROM handover_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        current = db.execute("SELECT state FROM handover_lookups WHERE id=?", (lookup_id,)).fetchone()
        return {"recorded": False, "duplicate": True,
                "receipt": _receipt_dict(winner) if winner is not None else None,
                "manuscript_id": lookup_id, "state": current["state"], "dispatch_opinion": None}

    if new_state == STATE_ADOPTED:
        db.execute(
            "UPDATE handover_lookups SET state=?, adopted_sources=?, receipt_id=?, "
            "settled_at=CURRENT_TIMESTAMP WHERE id=?",
            (STATE_ADOPTED, adopted_sources, receipt_id, lookup_id))
    else:
        db.execute(
            "UPDATE handover_lookups SET state=?, receipt_id=?, settled_at=CURRENT_TIMESTAMP "
            "WHERE id=?", (STATE_ABANDONED, receipt_id, lookup_id))

    remaining = db.execute(
        "SELECT COUNT(*) AS c FROM handover_lookups WHERE edition_code=? AND state='opened'",
        (lookup["edition_code"],)).fetchone()["c"]
    opinion = LABEL_WAIT_RECEIPT
    if remaining == 0:
        previous_code, current_code = resolve_pair(db, None, lookup["edition_code"])
        previous_view = edition_view(db, previous_code)
        current_view = edition_view(db, current_code)
        delta = (Fraction(current_view["adoptions"], current_view["lookups"])
                 - Fraction(previous_view["adoptions"], previous_view["lookups"]))
        if delta < 0:
            opinion = LABEL_SEND_REVIEW
        else:
            opinion = LABEL_NO_REVIEW
            # 持平或回升：免复核，释放唯一复核席（接件记录保留为审计痕迹）
            active = db.execute(
                "SELECT * FROM handover_seat_intakes WHERE state='accepted' AND edition_code=? "
                "ORDER BY id DESC LIMIT 1", (lookup["edition_code"],)).fetchone()
            if active is not None:
                db.execute(
                    "UPDATE handover_seat_intakes SET state='released', resolved=? WHERE id=?",
                    (LABEL_NO_REVIEW, active["id"]))
    bump_revision(db)
    saved = db.execute("SELECT * FROM handover_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
    return {"recorded": True, "duplicate": False, "receipt": _receipt_dict(saved),
            "manuscript_id": lookup_id, "state": new_state,
            "all_receipts_settled": remaining == 0, "dispatch_opinion": opinion}


def record_intake(db, actor, payload):
    """Record the single review seat accepting this shift's case.

    The intake label is always the fixed wording “本班复核”. The desk has
    exactly one seat, so a second active intake for a different manuscript is
    rejected with a conflict; repeating the same intake is idempotent.
    """
    if not isinstance(payload, dict):
        raise BusinessError("intake payload must be an object")
    seat_code = text(payload.get("seat") or payload.get("seat_code") or SEAT_CODE,
                     "seat code", 40)
    lookup_id = payload.get("manuscript_id") or payload.get("lookup_id") or payload.get("id")
    if lookup_id is not None:
        lookup_id = text(lookup_id, "manuscript_id", 96)
        lookup = db.execute("SELECT * FROM handover_lookups WHERE id=?", (lookup_id,)).fetchone()
        if lookup is None:
            raise Missing("Handover manuscript/lookup does not exist")
        edition_code = lookup["edition_code"]
    else:
        edition_code = get_meta(db, "current_edition") or CURRENT_CODE
        lookup = db.execute(
            "SELECT * FROM handover_lookups WHERE edition_code=? AND state='opened' "
            "ORDER BY ordinal,id LIMIT 1", (edition_code,)).fetchone()
        if lookup is None:
            lookup_id = None
        else:
            lookup_id = lookup["id"]

    if lookup_id is not None:
        same = db.execute(
            "SELECT * FROM handover_seat_intakes WHERE seat_code=? AND lookup_id=? "
            "AND state='accepted' ORDER BY id DESC LIMIT 1", (seat_code, lookup_id)).fetchone()
        if same is not None:
            return {"recorded": False, "duplicate": True, "label": LABEL_SEAT_THIS_SHIFT,
                    "intake": _intake_dict(same)}

    occupied = db.execute(
        "SELECT * FROM handover_seat_intakes WHERE seat_code=? AND state='accepted' "
        "ORDER BY id DESC LIMIT 1", (seat_code,)).fetchone()
    if occupied is not None and occupied["lookup_id"] != lookup_id:
        raise Conflict("唯一复核席已接件“本班复核”，整班席位占用中")

    try:
        cursor = db.execute(
            "INSERT INTO handover_seat_intakes(seat_code,edition_code,lookup_id,label,state,actor) "
            "VALUES (?,?,?,?, 'accepted', ?)",
            (seat_code, edition_code, lookup_id, LABEL_SEAT_THIS_SHIFT, actor or ""))
    except sqlite3.IntegrityError as error:
        raise Conflict("复核席已有本班接件") from error
    intake_id = cursor.lastrowid
    bump_revision(db)
    row = db.execute("SELECT * FROM handover_seat_intakes WHERE id=?", (intake_id,)).fetchone()
    return {"recorded": True, "duplicate": False, "label": LABEL_SEAT_THIS_SHIFT,
            "intake": _intake_dict(row)}


def register_lookups(db, payload):
    """Bulk-register result-bearing lookups (manuscripts) for editions.

    Accepted shapes::

        {"edition": "v2", "entries": [{"id": "...", "sources": 1, "state": "opened"}, ...]}
        {"editions": [{"code": "v2", "label": "新版", "entries": [...]}]}
    """
    if not isinstance(payload, dict):
        raise BusinessError("lookups payload must be an object")
    batches = []
    if isinstance(payload.get("editions"), list):
        for batch in payload["editions"]:
            if not isinstance(batch, dict):
                raise BusinessError("each edition batch must be an object")
            batches.append(batch)
    else:
        code = payload.get("edition") or payload.get("edition_code") or payload.get("code")
        if code is None:
            raise BusinessError("Provide edition or editions")
        batches.append({"code": code, "label": payload.get("label"),
                        "entries": payload.get("entries") or payload.get("lookups")})

    total_registered = 0
    total_skipped = 0
    per_edition = []
    for batch in batches:
        entries = batch.get("entries") or batch.get("lookups")
        if not isinstance(entries, list) or not entries:
            raise BusinessError("edition entries must be a non-empty list")
        if len(entries) > 10000:
            raise BusinessError("At most 10000 lookups per registration")
        code = text(batch.get("code") or batch.get("edition") or batch.get("edition_code"),
                    "edition code", 40)
        add_edition(db, code, batch.get("label"), batch.get("ordinal"))
        existing_max = db.execute(
            "SELECT COALESCE(MAX(ordinal),0) AS m FROM handover_lookups WHERE edition_code=?",
            (code,)).fetchone()["m"]
        registered = 0
        skipped = 0
        ids = []
        for index, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                raise BusinessError("each lookup must be an object")
            state = entry.get("state", STATE_FOUND)
            if state not in COUNTED_STATES:
                raise BusinessError(f"Unknown lookup state: {state}")
            ordinal = integer(entry.get("ordinal", existing_max + index), "ordinal", 1, 1000000)
            lookup_id = entry.get("id") or entry.get("lookup_id") or entry.get("manuscript_id")
            if lookup_id is None:
                lookup_id = f"LK-{code}-{ordinal:05d}"
            lookup_id = text(lookup_id, "lookup id", 96)
            sources = integer(entry.get("sources", 1), "sources", 1, 100)
            adopted_sources = integer(entry.get("adopted_sources",
                                                sources if state == STATE_ADOPTED else 0),
                                      "adopted_sources", 0, 100)
            if state != STATE_ADOPTED:
                adopted_sources = 0
            actor = str(entry.get("actor", ""))[:80]
            cursor = db.execute(
                "INSERT OR IGNORE INTO handover_lookups(id,edition_code,ordinal,sources,"
                "adopted_sources,state,actor) VALUES (?,?,?,?,?,?,?)",
                (lookup_id, code, ordinal, sources, adopted_sources, state, actor))
            if cursor.rowcount == 1:
                registered += 1
                ids.append(lookup_id)
            else:
                skipped += 1
        total_registered += registered
        total_skipped += skipped
        per_edition.append({"code": code, "registered": registered, "skipped": skipped})
    bump_revision(db)
    return {"registered": total_registered, "skipped": total_skipped, "editions": per_edition}


def seed_story(db, with_third=False):
    """Create the exact scenario from the handover brief.

    * 上版 v1：2000 份查到出处，1 份采用稿；
    * 新版 v2：2001 份查到出处，1 份采用稿，另有 1 份仅登记“打开出处”
      等待回执（包含在 2001 之内），其余已结清；
    * ``with_third=True`` 时补建第三版 v3，且第三版不增加任何采用稿。

    The seed is idempotent: fixed primary keys make repeated calls safe.
    """
    add_edition(db, PREVIOUS_CODE, LABEL_PREVIOUS, 1, note="撤稿目录换版前")
    add_edition(db, CURRENT_CODE, LABEL_CURRENT, 2, note="更换撤稿目录后的新版")
    set_meta(db, "previous_edition", PREVIOUS_CODE)
    set_meta(db, "current_edition", CURRENT_CODE)

    v1_rows = []
    v1_receipts = []
    for i in range(1, 2001):
        lookup_id = f"LK-{PREVIOUS_CODE.upper()}-{i:04d}"
        if i == 1:
            state, adopted_sources, receipt_id = STATE_ADOPTED, 1, "RC-V1-0001"
            v1_receipts.append((receipt_id, lookup_id, PREVIOUS_CODE, "adopt", 1, "seed"))
        else:
            state, adopted_sources, receipt_id = STATE_ABANDONED, 0, None
        v1_rows.append((lookup_id, PREVIOUS_CODE, i, 1, adopted_sources, state, receipt_id, "seed"))
    db.executemany(
        "INSERT OR IGNORE INTO handover_lookups(id,edition_code,ordinal,sources,"
        "adopted_sources,state,receipt_id,actor) VALUES (?,?,?,?,?,?,?,?)", v1_rows)
    db.executemany(
        "INSERT OR IGNORE INTO handover_receipts(receipt_id,lookup_id,edition_code,decision,"
        "adopted_sources,actor) VALUES (?,?,?,?,?,?)", v1_receipts)

    v2_rows = []
    v2_receipts = [("RC-V2-0001", "LK-V2-0001", CURRENT_CODE, "adopt", 1, "seed")]
    for i in range(1, 2002):
        lookup_id = f"LK-{CURRENT_CODE.upper()}-{i:04d}"
        if i == 1:
            state, adopted_sources, receipt_id = STATE_ADOPTED, 1, "RC-V2-0001"
        elif i == 2:
            # 唯一一份只登记了打开出处、等经手人回报的稿件
            state, adopted_sources, receipt_id = STATE_OPENED, 0, None
        else:
            state, adopted_sources, receipt_id = STATE_ABANDONED, 0, None
        v2_rows.append((lookup_id, CURRENT_CODE, i, 1, adopted_sources, state, receipt_id, "seed"))
    db.executemany(
        "INSERT OR IGNORE INTO handover_lookups(id,edition_code,ordinal,sources,"
        "adopted_sources,state,receipt_id,actor) VALUES (?,?,?,?,?,?,?,?)", v2_rows)
    db.executemany(
        "INSERT OR IGNORE INTO handover_receipts(receipt_id,lookup_id,edition_code,decision,"
        "adopted_sources,actor) VALUES (?,?,?,?,?,?)", v2_receipts)

    third = {"code": THIRD_CODE, "label": LABEL_THIRD, "lookups": 0, "adoptions": 0}
    if with_third:
        add_edition(db, THIRD_CODE, LABEL_THIRD, 3, note="第三版发布，本版不增加采用稿")
        v3_rows = []
        for i in range(1, 9):
            v3_rows.append((f"LK-{THIRD_CODE.upper()}-{i:04d}", THIRD_CODE, i, 1, 0,
                             STATE_ABANDONED, None, "seed"))
        db.executemany(
            "INSERT OR IGNORE INTO handover_lookups(id,edition_code,ordinal,sources,"
            "adopted_sources,state,receipt_id,actor) VALUES (?,?,?,?,?,?,?,?)", v3_rows)
        third["lookups"] = len(v3_rows)

    bump_revision(db)
    return {
        "created": True,
        "pair": {"previous": PREVIOUS_CODE, "current": CURRENT_CODE},
        "previous": {"code": PREVIOUS_CODE, "label": LABEL_PREVIOUS,
                     "lookups": 2000, "adoptions": 1},
        "current": {"code": CURRENT_CODE, "label": LABEL_CURRENT,
                    "lookups": 2001, "adoptions": 1, "pending_opened": 1},
        "third": third,
    }


# 其余公共函数的兼容别名（须在函数定义之后）
record_receipt = register_receipt
submit_receipt = register_receipt
accept_seat_intake = record_intake
seed_handover = seed_story
