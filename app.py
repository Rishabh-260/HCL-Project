from datetime import timedelta
from pathlib import Path
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from planning.data import read_book
from planning.decisions import fmt
from planning.demo import demonstration
from planning.evidence import applicable, deadline, initial_scope, priority, search
from planning.forecast import scores
from planning.model import Commitment, Scenario, Snapshot
from planning.service import analyze

BOOK = Path(__file__).with_name("IIT_Supply_Chain_Hackathon_Dataset 1.xlsx")
MODES = {"confirmed": "Confirmed only", "promise": "PO promises", "early": "Delay · early bound", "late": "Delay · late bound"}
state = st.session_state

def label(key):
    return " · ".join(key)

def source():
    choices = (["Supplied workbook"] if BOOK.is_file() else []) + ["Upload workbook", "Demonstration"]
    with st.popover("Data source"):
        mode = st.radio("Source", choices, key="source_choice")
    demo = mode == "Demonstration"
    if demo:
        st.warning("Demonstration · Synthetic data only")
    try:
        if mode == "Upload workbook":
            upload = st.file_uploader("Choose a supply chain workbook", type="xlsx")
            if not upload:
                state.pop("result", None)
                st.button("Explore demonstration", on_click=state.update, kwargs={"source_choice": "Demonstration"})
                st.stop()
            content = upload.getvalue()
        else:
            content = None if demo else BOOK.read_bytes()
        if state.get("source_id") != (mode, content):
            state.pop("result", None)
            state.dataset = demonstration() if demo else read_book(content)
            state.source_id = mode, content
            state.generation = state.get("generation", 0) + 1
    except (ValueError, OSError) as exc:
        state.pop("result", None)
        st.error(f"Cannot load workbook. {exc}")
        st.stop()
    return state.dataset, mode

def scope(data):
    default = initial_scope(data)
    products, sites = zip(*data.history)
    with st.popover("Scope"):
        all_sites = st.toggle("All products and warehouses", key=f"all{state.generation}")
        if all_sites:
            return tuple(sorted(data.history))
        selected = st.multiselect("Products", sorted(set(products)), [default[0][0]], key=f"p{state.generation}")
        locations = st.multiselect("Warehouses", sorted(set(sites)), [w for _, w in default], key=f"w{state.generation}")
        keys = tuple(sorted((p, w) for p, w in data.history if p in selected and w in locations))
        if not keys:
            st.warning("Select a product and warehouse with shared history.")
            st.stop()
        return keys

def priority_input(snapshot, token):
    data = snapshot.data
    def order_by(key):
        stock = data.history[key].Closing_Stock.get(data.cutoff)
        return not priority(applicable(data, key)), float("inf") if pd.isna(stock) else stock
    keys = sorted(snapshot.scope, key=order_by)
    key = st.selectbox("Product and ship-from site", keys, format_func=label, key=f"{token}-site-{keys}")
    limit = deadline(applicable(data, key))
    days = snapshot.days
    index = days.index(limit) if limit in days else 6
    due = st.selectbox("Assumed due date", days, index=index, format_func=fmt, key=f"{token}-due-{key}")
    quantity = st.number_input("Priority units", min_value=1, value=None, key=f"{token}-qty-{key}")
    treatment = st.radio("Forecast treatment", ["additional", "included"], horizontal=True, key=f"{token}-treatment")
    st.caption("Included uses the larger of the order and the day's forecast. Additional adds the order once.")
    if quantity:
        return Commitment(key, due, quantity, treatment)

def controls(data):
    keys = scope(data)
    revision = state.get("revision", 0)
    token = f"{state.generation}-{revision}"
    with st.popover("Scenario", type="primary"):
        supply = st.selectbox("Inbound supply", list(MODES), format_func=MODES.get, key=f"{token}-supply")
        reserve = st.number_input("Reserve per site", min_value=0, value=None, placeholder="Unknown", key=f"{token}-reserve")
        snapshot = Snapshot(data, keys, reserve)
        order = priority_input(snapshot, token) if st.toggle("Test a priority order", key=f"{token}-order") else None
        st.button("Reset assumptions", on_click=state.update, kwargs={"revision": revision + 1})

    scenario = Scenario(supply, order)
    params = token, keys, reserve, scenario
    if "result" not in state or state.params != params:
        state.result = analyze(snapshot, scenario)
        state.params = params
        state.selection = state.result.cases[0].key
    return state.result

def summary(result, mode):
    snap = result.snapshot
    details = [mode, f"Analysis {snap.cutoff:%d %b %Y}", f"{fmt(snap.days[0])} – {fmt(snap.days[-1])}",
               MODES[result.scenario.supply]]
    if snap.reserve is not None:
        details.append(f"Reserve {snap.reserve:,} per site")
    if order := result.scenario.order:
        details.append(f"{label(order.key)} · {order.quantity:,} {order.treatment} units due {fmt(order.due)}")
    st.caption("  /  ".join(details))
    usable = [c for c in result.cases if c.active]
    if len(usable) < len(result.cases):
        st.warning("Totals exclude cases with missing demand or unusable stock.")
    first, total, action = st.columns([1, 1, 3])
    first.metric("Earliest shortage", fmt(result.earliest) if result.earliest else ("None" if usable else "Unknown"))
    total.metric("Unmet units · 7 days", f"{result.affected:,}" if usable else "—")
    top = result.cases[0]
    action.markdown(f"**Next step · {label(top.key)}**  \n{top.recommendation}")

def risk(plan):
    if not plan:
        return "Blocked"
    if plan.first:
        text = f"{fmt(plan.first.date)} · {plan.first.unmet:,} first · {plan.total:,} unmet"
        return text + (f" · {plan.missed_order:,} priority" if plan.missed_order else "")
    if plan.breach:
        return f"{fmt(plan.breach.date)} · Reserve short {plan.breach.buffer_gap:,}"
    return f"Forecast covered · {plan.days[-1].closing:,} left"

def ranking(result):
    products, sites = zip(*result.snapshot.scope)
    st.subheader("Risk ranking")
    st.caption(f"{', '.join(sorted(set(products)))} / {', '.join(sorted(set(sites)))}")
    with st.container(height=300 if len(result.cases) > 3 else "content", border=False):
        for i, c in enumerate(result.cases, 1):
            selected = state.selection == c.key
            st.button(f"**{i}. {label(c.key)}**  \n{risk(c.active)}", width="stretch",
                      type="primary" if selected else "secondary", key=f"{'chosen' if selected else 'pick'}_{i}",
                      on_click=state.update, kwargs={"selection": c.key})
    st.caption("Priority misses first, then earlier and larger gaps. Reserve breaches rank separately.")
    return next(c for c in result.cases if c.key == state.selection)

def priority_note(case, result):
    memo = priority(case.docs)
    limit = deadline(case.docs)
    order = result.scenario.order
    if memo and (not order or order.key == case.key):
        date_hint = f"By {fmt(limit)} if counted from {fmt(memo.effective)}." if limit else "Date unknown."
        st.warning(f"{memo.id} · {date_hint} Confirm priority quantity, site and due date.")
    if case.alternative:
        other = "included" if order.treatment == "additional" else "additional"
        for name, plan in [(order.treatment, case.active), (other, case.alternative)]:
            st.write(f"**{name.title()}** · {plan.total:,} unmet, {plan.missed_order:,} priority")
        if limit and order.due > limit:
            st.caption("The test date exceeds the memo’s implied deadline.")
    elif limit and case.active and not order:
        if limits := case.active.order_limits(limit):
            basis = "before reserve" if case.active.reserve is None else "after reserve"
            st.caption(f"On {fmt(limit)}, up to {limits[0]:,} included or {limits[1]:,} extra units fit this week {basis}.")
    fc = case.forecast
    change = f"{fc.growth:+.1%}" if fc.growth is not None else "unknown"
    st.caption(f"Orders vs prior week · {change} ({fc.count}/7 vs {fc.previous_count}/7 days). No extra uplift.")

def projection(case):
    st.subheader(f"Daily balance · {label(case.key)}")
    if case.blocked:
        st.warning(case.blocked)
        return
    plan = case.active
    table = pd.DataFrame(plan.days).set_index("date").rename(index=fmt)
    fig = go.Figure()
    baseline = [d.closing for d in case.baseline.days]
    if baseline != table.closing.tolist():
        fig.add_scatter(x=table.index, y=baseline, name="Baseline", line_dash="dot")
    if plan != case.baseline:
        st.caption(f"Original baseline · {risk(case.baseline)}")
    fig.add_scatter(x=table.index, y=table.closing, name="Closing stock", mode="lines+markers", line_color="#087668")
    if plan.total:
        fig.add_bar(x=table.index, y=table.unmet, name="Unmet units", marker_color="#cb5246")
    if plan.reserve is not None:
        fig.add_hline(y=plan.reserve, line_dash="dash", annotation_text="Reserve")
    fig.update_layout(height=240, margin=dict(t=20, b=0), hovermode="x unified", legend_orientation="h",
                      yaxis_rangemode="tozero")
    st.plotly_chart(fig, config={"displayModeBar": False})
    order_columns = ["priority", "demand"] if plan.order else []
    columns = ["opening", "received", "forecast", *order_columns, "closing", "unmet"]
    st.dataframe(table[columns].T.rename(index=str.title), width="stretch")
    if plan.breach:
        st.caption(f"Reserve first breached {fmt(plan.breach.date)} by {plan.breach.buffer_gap:,} units.")
    elif plan.reserve is None:
        st.caption("Reserve unknown. Set a floor in Scenario to check buffer risk.")

def passage(doc):
    st.caption(f"{doc.title} · {doc.id} · {doc.effective:%d %b %Y} · {doc.source}")
    st.text(doc.body)

def evidence(case, snapshot):
    st.subheader("Supplier evidence")
    seen = set()
    for doc in case.docs:
        if doc.kind.lower().startswith("supplier") and doc.tags not in seen:
            passage(doc)
            seen.add(doc.tags)
    if not seen:
        st.caption("No current supplier update for this case.")
    for review in case.reviews:
        po = review.po
        units = f"{po.remaining:,} units" if po.status != "ambiguous" else "Unresolved units"
        timing = f"Promised {fmt(po.promised)}" if po.promised else "Unknown date"
        if review.delay:
            timing += f" · Delay estimate {fmt(review.delay[0])} – {fmt(review.delay[1])}"
        credited = f"Counted {fmt(review.counted_on)}" if review.counted_on in snapshot.days else "Excluded this week"
        st.write(f"**{po.id} · {po.supplier} · {po.key[1]}**  \n{units} · {po.status} · {timing} · {credited}")
        st.caption(f"{po.source} · {' '.join(review.warnings)}")
    if not case.reviews:
        st.caption("No outstanding PO identified.")
    elif case.active:
        with st.expander("Compare receipt scenarios"):
            rows = [{"Supply": MODES[m], "Receipts": sum(d.received for d in p.days), "Unmet": p.total,
                     "Priority miss": p.missed_order, "Closing": p.days[-1].closing}
                    for m, p in case.supply_comparison.items()]
            st.dataframe(rows, hide_index=True)
    for issue in snapshot.data.issues:
        if issue.key == case.key and str(snapshot.cutoff) in issue.detail:
            st.warning(f"{issue.source} · {issue.detail}")
    with st.expander("Search current documents"):
        hits = search(case.docs, st.text_input("Search passages"))
        if not hits:
            st.caption("No matching documents.")
        for doc in hits:
            passage(doc)

def audit(case, result):
    snap = result.snapshot
    evaluation, checks, raw = st.tabs(["Forecast quality", "Validation", "Original records"])
    with evaluation:
        st.caption(f"{label(case.key)} · Four weekly holdouts. Errors use the same observed days for each method.")
        if case.evaluation:
            st.dataframe(scores(case.evaluation), hide_index=True)
            latest = [r for r in case.evaluation if r["Origin"] == snap.cutoff - timedelta(days=7)]
            if latest:
                st.caption(f"Last week’s 7-day mean MAE · {scores(latest)[0]['MAE']:.2f} units/day")
            with st.expander("Selected scope"):
                st.dataframe(result.evaluation, hide_index=True)
        else:
            st.caption("Insufficient history for comparison.")
    with checks:
        issues = [i for i in snap.data.issues if i.key in (case.key, None)]
        st.caption(f"{len(issues)} flags · {case.forecast.stockout_days} recent zero closes. Missing orders stay missing.")
        if issues:
            st.dataframe([{"Source": i.source, "Finding": i.detail} for i in reversed(issues)], hide_index=True)
        frame = snap.data.history[case.key]
        st.dataframe(frame.loc[frame.index >= snap.cutoff - timedelta(days=6)])
    with raw:
        sheet = st.selectbox("Original sheet", list(snap.data.raw))
        st.dataframe(snap.data.raw[sheet].astype("string").fillna(""))

def main():
    st.set_page_config(page_title="Supply planner", layout="wide")
    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Seven-day supply plan", width="content")
        data, mode = source()
        result = controls(data)
    summary(result, mode)
    queue, chart = st.columns([1, 2.3], border=True)
    with queue:
        case = ranking(result)
        priority_note(case, result)
    with chart:
        projection(case)
    if case.key != result.cases[0].key:
        st.info(case.recommendation)
    left, right = st.columns([1, 1.2], border=True)
    with left:
        evidence(case, result.snapshot)
    with right:
        st.subheader(f"Options · {label(case.key)}")
        for option in case.options:
            st.markdown(f"**{option.name} · {option.status}**  \n{option.timing} · {option.outcome}  \n{option.cost}")
            st.caption(option.verify)
    audit(case, result)

if __name__ == "__main__":
    main()
