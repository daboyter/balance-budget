"""
bulk.py: apply a reviewed list of categories in one go.

Used for answers collected outside the app (by an AI assistant going through
a year of history with you, say). The plan is a JSON file:

    {
      "new_subcategories": [
        {"section": "HOUSING", "name": "Household Goods", "kind": "envelope"}, ...],
      "groups": [
        {"key": "CASEYS", "category": "FOOD/Grocery", "rule": true}, ...],
      "transactions": [
        {"id": 123, "category": "HOUSING/Repairs",
         "merchant": "optional new name", "note": "optional note"}, ...]
    }

  groups        every uncategorized transaction whose merchant groups under
                `key` (the first two identifying words; `manage.py
                uncategorized` lists them) gets `category`
  transactions  single transactions by id, whatever their category now
  category      "SECTION/Name", or "ignore" / "transfer"
  rule          also save a Merchant Map rule for the key, unless it would
                also match transactions already filed somewhere else

Only transactions still uncategorized are touched by `groups`, so nothing
anyone sorted by hand is overwritten. Run through manage.py (with
--dry-run first).
"""

from collections import defaultdict

import config
import store
from merchants import MerchantMap, Rule, normalize


def group_key(merchant):
    return " ".join(normalize(merchant).split()[:2]) or merchant


def uncategorized(conn):
    """{key: [rows]} for everything still waiting for a category."""
    groups = defaultdict(list)
    for r in conn.execute("SELECT id, merchant, bank_description, cents, date, subcategory_id FROM transactions "
                          "WHERE kind = 'spend' AND subcategory_id IS NULL AND possible_duplicate_of IS NULL "
                          "ORDER BY date"):
        groups[group_key(r["merchant"])].append(r)
    return groups


def _resolve(conn, category):
    """'FOOD/Grocery' | 'ignore' | 'transfer' -> (kind, subcategory id)."""
    if category == "ignore":
        return config.KIND_IGNORE, None
    if category == "transfer":
        return config.KIND_TRANSFER, None
    section, _, name = category.partition("/")
    sid = store.subcategory_id(conn, section, name)
    if sid is None:
        raise ValueError(f"no budget line {category!r}")
    return config.KIND_SPEND, sid


def apply_plan(conn, plan, username):
    report = defaultdict(int)
    notes = []
    for s in plan.get("new_subcategories", []):
        if store.subcategory_id(conn, s["section"], s["name"]) is None:
            store.add_subcategory(conn, s["section"], s["name"], s["kind"], username,
                                  due_note=s.get("due_note"), detail_group=s.get("detail_group"))
            report["budget lines added"] += 1

    waiting = uncategorized(conn)

    for g in plan.get("groups", []):
        kind, sid = _resolve(conn, g["category"])
        rows = waiting.pop(g["key"], [])
        for r in rows:
            store.categorize(conn, r["id"], username, subcategory_id=sid, kind=kind)
        report["transactions categorized"] += len(rows)
        if not rows:
            notes.append(f"nothing uncategorized under {g['key']!r} any more (sorted already?)")
        if g.get("rule") and rows:
            pattern = g["key"].lower()
            ok, why = _rule_is_safe(conn, pattern, sid, kind, {r["id"] for r in rows})
            if ok:
                action = {config.KIND_SPEND: config.RULE_CATEGORIZE, config.KIND_TRANSFER: config.RULE_TRANSFER,
                          config.KIND_IGNORE: config.RULE_IGNORE}[kind]
                store.add_rule(conn, pattern, None, None, action, sid, username, notes="category review")
                report["rules saved"] += 1
            else:
                notes.append(f"no rule for {pattern!r}: {why}")

    for t in plan.get("transactions", []):
        kind, sid = _resolve(conn, t["category"])
        store.categorize(conn, t["id"], username, subcategory_id=sid, kind=kind, merchant=t.get("merchant"))
        if t.get("note"):
            store.set_note(conn, t["id"], t["note"], username)
        report["single transactions set"] += 1
    return dict(report), notes


def _rule_is_safe(conn, pattern, sid, kind, own_ids):
    """A new rule must not also match transactions already filed under something else."""
    if len(pattern) < 4:
        return False, "too short to be specific"
    probe = MerchantMap([Rule(pattern=pattern)])
    for r in conn.execute("SELECT id, merchant, bank_description, kind, subcategory_id FROM transactions "
                          "WHERE NOT (kind = 'spend' AND subcategory_id IS NULL)"):
        if r["id"] in own_ids:
            continue
        if probe.match(r["bank_description"] or r["merchant"]) or probe.match(r["merchant"]):
            if (r["kind"], r["subcategory_id"]) != (kind, sid):
                return False, f"it would also match {r['merchant']!r}, filed elsewhere"
    return True, ""
