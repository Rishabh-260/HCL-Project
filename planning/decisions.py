"""Compare timing, incremental costs and residual demand. No action is executed."""

from dataclasses import dataclass
from datetime import timedelta

from .evidence import deadline, priority, terms, unique_term


@dataclass(frozen=True)
class Option:
    name: str
    status: str
    timing: str
    cost: str
    outcome: str
    verify: str


def fmt(day):
    return day.strftime("%d %b")


def residual(plan):
    text = f"{plan.total:,} unmet"
    if plan.order:
        text += f" · {plan.missed_order:,} priority"
    return text


def status(plan, revised, eta, target):
    if eta > target:
        return "Too late for deadline"
    if not plan.total:
        return "Standby"
    if revised.total == plan.total:
        return "Too late for gap"
    return "Partial" if revised.total else "Conditional"


def transfer(case, cases, snapshot, target):
    plan = case.active
    rules = terms(case.docs, r"transfers normally require (\w+) calendar days")
    lead = unique_term(rules)
    donors = [c for c in cases if c.key[0] == case.key[0] and c.key != case.key and c.active]
    if not lead or not lead[0] or not donors:
        reason = "Include a donor with usable stock and orders." if not donors else "Verify transit rules."
        return Option("Internal transfer", "Unresolved", "Arrival unverified", "Freight unknown", residual(plan), reason)

    # All routes use the same lead time and reserve. A site with unmet demand has a minimum of zero.
    donor = max(donors, key=lambda c: c.active.minimum)
    capacity = max(0, donor.active.minimum - (snapshot.reserve or 0))
    qty = min(capacity, plan.total)
    eta = snapshot.cutoff + timedelta(days=lead[0])
    revised = plan.with_delivery(eta, qty)
    feasibility = status(plan, revised, eta, target) if capacity else "No surplus"
    timing = f"{donor.key[1]} → {fmt(eta)} · {lead[0]} days if sent now ({rules[0][0].id})"
    reserve = "before any reserve" if snapshot.reserve is None else f"after {snapshot.reserve:,} reserve"
    checks = f"At most {capacity:,} units {reserve}. Verify local commitments, buffer and logistics approval."
    for doc in donor.docs:
        if donor.key[1] in doc.tags and doc.kind.lower() == "warehouse guideline":
            checks += f" {doc.id} ({fmt(doc.effective)}) · {doc.body}"
    if qty:
        checks += f" Donor minimum after dispatch · {donor.active.minimum - qty:,} units."
    if eta.weekday() >= 5 and any("weekend" in d.body.lower() for d in case.docs):
        checks += " Arrange weekend receiving in advance."
    outcome = f"If {qty:,} sent · {residual(revised)}" if qty else residual(plan)
    return Option("Internal transfer", feasibility, timing, "Freight unknown", outcome, checks)


def backup_cost(receipts, product, vendor, premium, units):
    standard = [p for p in receipts if p.key[0] == product and p.supplier != vendor
                and p.price and p.actual and p.status.startswith("delivered")]
    if not standard:
        return f"+{premium}% · standard unit cost unknown"
    po = max(standard, key=lambda p: (p.actual, p.id))
    normal = units * po.price
    extra = normal * premium / 100
    return (f"{units:,} units · ₹{normal:,.2f} standard → ₹{normal + extra:,.2f} "
            f"(+₹{extra:,.2f}, {premium}% over {po.id})")


def backup(case, snapshot, target):
    plan = case.active
    offers = terms(case.docs, r"(\d+) (?:percent|%) premium")
    premium = unique_term(offers)
    suppliers = {tag for d, _ in offers for tag in d.tags if tag not in {case.key[0], "ALL"}}
    if len(suppliers) != 1 or not premium:
        return Option("Backup purchase", "Unresolved", "No verified date", "Comparable quote missing",
                      residual(plan), "Confirm supplier, quantity, price, capacity and approval.")

    vendor = suppliers.pop()
    cost = backup_cost(snapshot.data.receipts, case.key[0], vendor, premium[0], plan.total or 1)
    checks = f"Get written quantity, price and ETA, vendor clearance and premium approval ({offers[0][0].id})."
    docs = [d for d in case.docs if vendor in d.tags]
    leads = terms(docs, r"lead time may range from (\w+) to (\w+) days")
    lead = unique_term(leads)
    if not lead or not 0 < lead[0] <= lead[1]:
        return Option(f"Backup · {vendor}", "Unresolved", "Check lead time", cost, residual(plan), checks)
    early, late = (snapshot.cutoff + timedelta(days=n) for n in lead)
    timing = f"{fmt(early)} – {fmt(late)} if accepted now ({leads[0][0].id})"
    if early <= target < late:
        timing += " · late bound misses deadline"
    best = plan.with_delivery(early, plan.total)
    outcome = residual(plan)
    if plan.total:
        worst = plan.with_delivery(late, plan.total)
        outcome = f"Early · {residual(best)} / late · {residual(worst)}"
    return Option(f"Backup · {vendor}", status(plan, best, early, target), timing, cost, outcome, checks)


def compare(case, cases, snapshot):
    plan = case.active
    if not plan:
        return (), "Verify closing stock and order history before assessing coverage."
    memo = priority(case.docs)
    order_day = plan.order.due if plan.order else None
    target = order_day or deadline(case.docs) or snapshot.days[-1]
    move = transfer(case, cases, snapshot, target)
    buy = backup(case, snapshot, target)
    timing = f"First gap {fmt(plan.first.date)}" if plan.first else f"Through {fmt(snapshot.days[-1])}"
    current = Option("Current plan", "Exposed" if plan.total else "Monitor", timing, "No added spend",
                     residual(plan), "Verify usable stock and promised arrivals.")
    escalate = Option("Customer escalation", "Review now" if plan.total or memo else "Standby",
                      f"Check by {fmt(target)}", "Commercial impact unknown", residual(plan),
                      "Agree allocation or a revised date with the account team. Changes need approval.")

    if plan.missed_order:
        action = f"Escalate {plan.missed_order:,} priority units at risk on {fmt(order_day)}. Confirm recovery now."
    elif plan.total:
        action = f"Escalate the {plan.total:,}-unit gap. Verify supply before {fmt(plan.first.date)}."
    elif plan.breach:
        action = f"Review the reserve before {fmt(plan.breach.date)}. Forecast demand is covered."
    elif memo and not order_day:
        action = "Confirm the priority quantity, site and due date. Monitor orders and verify usable stock."
    else:
        action = "Monitor orders and usable stock daily. No extra supply is indicated."
    if plan.total and move.status in {"Conditional", "Partial"}:
        action += " Verify donor reserve and dispatch approval."
    if plan.total and buy.status in {"Conditional", "Partial"}:
        action += " Request a written backup ETA."
    if not plan.total and any(r.delay for r in case.reviews):
        action += " Request a revised supplier date."
    confirmed = case.supply_comparison["confirmed"].total
    if confirmed > plan.total:
        action = (f"Confirm the assumed receipt. Confirmed supply alone leaves {confirmed:,} units unmet. "
                  + (action if plan.total else "Escalate if the supplier cannot commit."))
    return (current, move, buy, escalate), action
