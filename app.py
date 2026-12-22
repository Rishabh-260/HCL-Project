import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from planning.data import BOOK, read_book
from planning.decisions import fmt
from planning.evidence import applicable, deadline, initial_scope, priority, search
from planning.forecast import scores
from planning.service import MODES, Commitment, Scenario, Snapshot, analyze

state = st.session_state
label = " · ".join

def load_data():
    content = BOOK.read_bytes()
    if state.get("workbook") != content:
        state.data = read_book(content)
        state.workbook = content
        state.pop("result", None)
    return state.data

def priority_input(snap, token):
    def sort_key(key):
        stock = snap.data.history[key].Closing_Stock.get(snap.cutoff)
        return not priority(applicable(snap.data, key)), float("inf") if pd.isna(stock) else stock
    keys = sorted(snap.scope, key=sort_key)
    key = st.selectbox("Ship from", keys, format_func=label, key=f"{token}-site-{keys}")
    limit = deadline(applicable(snap.data, key))
    index = snap.days.index(limit) if limit in snap.days else 6
    due = st.selectbox("Assumed due date", snap.days, index, format_func=fmt, key=f"{token}-date-{key}")
    qty = st.number_input("Priority units", min_value=1, value=None, key=f"{token}-qty-{key}")
    treatment = st.radio("Demand", ["additional", "included"], horizontal=True, key=f"{token}-how")
    if qty:
        return Commitment(key, due, qty, treatment)

def controls(data):
    default = initial_scope(data)
    keys = sorted(data.history)
    with st.popover("Scope"):
        if not st.toggle("All products and warehouses"):
            products, sites = map(set, zip(*keys))
            selected = st.multiselect("Products", sorted(products), [default[0][0]])
            locations = st.multiselect("Warehouses", sorted(sites), [w for _, w in default])
            keys = [(p, w) for p, w in keys if p in selected and w in locations]
            if not keys:
                st.warning("Select a product and warehouse with shared history.")
                st.stop()
    token = state.get("revision", 0)
    with st.popover("Scenario", type="primary"):
        mode = st.selectbox("Supply", list(MODES), format_func=MODES.get, key=f"{token}-supply")
        reserve = st.number_input("Reserve per site", min_value=0, value=None, key=f"{token}-reserve")
        snap = Snapshot(data, tuple(keys), reserve)
        order = priority_input(snap, token) if st.toggle("Test priority order", key=f"{token}-order") else None
        st.button("Reset assumptions", on_click=state.update, kwargs={"revision": token + 1})
    scenario = Scenario(mode, order)
    params = token, keys, reserve, scenario
    if "result" not in state or state.params != params:
        state.result = analyze(snap, scenario)
        state.params = params
        state.selection = state.result.cases[0].key
    return state.result

def risk(plan):
    if not plan:
        return "Blocked"
    if plan.first:
        priority_gap = f" · {plan.missed_order} priority" if plan.missed_order else ""
        return f"{fmt(plan.first.date)} · {plan.first.unmet} first · {plan.total} unmet{priority_gap}"
    if plan.breach:
        return f"{fmt(plan.breach.date)} · Reserve short {plan.breach.buffer_gap}"
    return f"Covered · {plan.days[-1].closing:,} left"

def ranking(result):
    products, sites = map(set, zip(*result.snapshot.scope))
    st.subheader("Risk ranking")
    st.caption(f"{', '.join(sorted(products))} / {', '.join(sorted(sites))}")
    with st.container(height=300 if len(result.cases) > 3 else "content", border=False):
        for i, case in enumerate(result.cases, 1):
            selected = state.selection == case.key
            st.button(f"**{i}. {label(case.key)}**  \n{risk(case.active)}", width="stretch",
                      type="primary" if selected else "secondary", key=f"{'chosen' if selected else 'pick'}_{i}",
                      on_click=state.update, kwargs={"selection": case.key})
    case = next(c for c in result.cases if c.key == state.selection)
    memo, limit = priority(case.docs), deadline(case.docs)
    if memo and not result.scenario.order:
        due = f"By {fmt(limit)} from {fmt(memo.effective)}." if limit else "Date unknown."
        st.warning(f"{memo.id} · {due} Verify quantity, site and date.")
        if limit and case.active and (limits := case.active.order_limits(limit)):
            basis = "before reserve" if case.active.reserve is None else "after reserve"
            st.caption(f"Capacity {basis} · {limits[0]} included or {limits[1]} additional units.")
    if case.alternative:
        for plan in (case.active, case.alternative):
            st.write(f"**{plan.order.treatment.title()}** · {plan.total} unmet, {plan.missed_order} priority")
        if limit and case.active.order.due > limit:
            st.warning("Test date exceeds the memo’s implied deadline.")
    fc = case.forecast
    change = f"{fc.growth:+.1%}" if fc.growth is not None else "unknown"
    st.caption(f"Forecast · {fc.method} | Weekly order change {change} · {fc.count}/7 days observed.")
    return case

def projection(case):
    st.subheader(f"Daily balance · {label(case.key)}")
    if case.blocked:
        st.warning(case.blocked)
        return
    plan = case.active
    table = pd.DataFrame(plan.days).set_index("date").rename(index=fmt)
    fig = go.Figure()
    fig.add_scatter(x=table.index, y=table.closing, name="Closing stock", mode="lines+markers", line_color="#087668")
    if plan != case.baseline:
        st.caption(f"Baseline · {risk(case.baseline)}")
        fig.add_scatter(x=table.index, y=[d.closing for d in case.baseline.days], name="Baseline", line_dash="dot")
    if plan.total:
        fig.add_bar(x=table.index, y=table.unmet, name="Unmet", marker_color="#cb5246")
    if plan.reserve is not None:
        fig.add_hline(y=plan.reserve, line_dash="dash", annotation_text="Reserve")
    else:
        st.caption("Reserve unknown. Set a floor in Scenario to check buffer risk.")
    fig.update_layout(height=240, margin=dict(t=20, b=0), hovermode="x unified", legend_orientation="h", yaxis_rangemode="tozero")
    st.plotly_chart(fig, config={"displayModeBar": False})
    columns = ["opening", "received", "forecast"] + (["priority", "demand"] if plan.order else []) + ["closing", "unmet"]
    st.dataframe(table[columns].T.rename(index=str.title))
    if plan.breach:
        st.caption(f"Reserve first breached {fmt(plan.breach.date)} by {plan.breach.buffer_gap} units.")

def passage(doc):
    st.caption(f"{doc.title} · {doc.id} · {doc.effective:%d %b %Y} · {doc.source}")
    st.text(doc.body)

def evidence(case, snap):
    st.subheader("Supplier evidence")
    latest = {d.tags: d for d in reversed(case.docs) if d.kind.lower().startswith("supplier")}
    for doc in sorted(latest.values(), key=lambda d: d.effective, reverse=True):
        passage(doc)
    if not latest:
        st.caption("No current supplier update.")
    for item in case.reviews:
        po = item.po
        units = f"{po.remaining} units" if po.remaining is not None else "Units unresolved"
        timing = f"Promised {fmt(po.promised)}" if po.promised else "Unknown date"
        if item.delay:
            timing += f" · Delay estimate {fmt(item.delay[0])} – {fmt(item.delay[1])}"
        credit = f"Counted {fmt(item.counted_on)}" if item.counted_on in snap.days else "Excluded this week"
        st.write(f"**{po.id} · {po.supplier} · {po.key[1]}**  \n{units} · {po.status} · {timing} · {credit}")
        st.caption(f"{po.source} · {' '.join(item.warnings)}")
    if not case.reviews:
        st.caption("No outstanding PO identified.")
    # elif case.active:
    #     with st.expander("Compare receipt scenarios"):
    #         st.dataframe([{"Supply": MODES[m], "Receipts": sum(d.received for d in p.days),
    #                        "Unmet": p.total, "Priority miss": p.missed_order, "Closing": p.days[-1].closing}
    #                       for m, p in case.supply_comparison.items()], hide_index=True)
    # with st.expander("Search current documents"):
    #     hits = search(case.docs, st.text_input("Search passages"))
    #     for doc in hits:
    #         passage(doc)
    #     if not hits:
    #         st.caption("No matching documents.")

def main():
    st.set_page_config(page_title="Supply planner", layout="wide")
    data = load_data()
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Seven-day supply plan", width="content")
        result = controls(data)
    snap, scenario = result.snapshot, result.scenario
    # st.caption(f"Analysis {snap.cutoff:%d %b %Y} / {fmt(snap.days[0])} – {fmt(snap.days[-1])} / {MODES[scenario.supply]}")
    if order := scenario.order:
        st.info(f"Assumed order · {label(order.key)} · {order.quantity:,} {order.treatment} units due {fmt(order.due)}")
    count = sum(bool(c.active) for c in result.cases)
    if count < len(result.cases):
        st.warning("Totals exclude blocked cases.")
    first, total, action = st.columns([1, 1, 3])
    first.metric("Earliest shortage", fmt(result.earliest) if result.earliest else ("None" if count else "Unknown"))
    total.metric("Unmet units · 7 days", result.affected if count else "—")
    top = result.cases[0]
    action.markdown(f"**Next step · {label(top.key)}**  \n{top.recommendation}")
    queue, chart = st.columns([1, 2.3], border=True)
    with queue:
        case = ranking(result)
    with chart:
        projection(case)
    if case.key != top.key:
        st.info(case.recommendation)
    issues = [i for i in data.issues if i.key in (case.key, None)]
    left, right = st.columns([1, 1.2], border=True)
    with left:
        evidence(case, snap)
        for issue in issues:
            if str(snap.cutoff) in issue.detail:
                st.warning(f"{issue.source} · {issue.detail}")
    with right:
        st.subheader(f"Options · {label(case.key)}")
        for option in case.options:
            st.markdown(f"**{option.name} · {option.status}**  \n{option.timing} · {option.outcome}  \n{option.cost}")
            st.caption(option.verify)
    quality, checks, records = st.tabs(["Forecast quality", "Validation", "Original records"])
    with quality:
        st.caption(f"{label(case.key)} · Four weekly holdouts on matched days.")
        if case.evaluation:
            st.dataframe(scores(case.evaluation), hide_index=True)
            # with st.expander("Selected scope"):
            #     st.dataframe(result.evaluation, hide_index=True)
        else:
            st.caption("Insufficient history for comparison.")
    # with checks:
    #     st.caption(f"{len(issues)} flags · {case.forecast.stockout_days} recent zero closes. Missing orders stay missing.")
    #     st.dataframe(issues, hide_index=True)
    #     st.dataframe(data.history[case.key].tail(7))
    # with records:
    #     sheet = st.selectbox("Original sheet", list(data.raw))
    #     st.dataframe(data.raw[sheet].astype("string").fillna(""))

if __name__ == "__main__":
    main()
