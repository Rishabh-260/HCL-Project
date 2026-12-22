# Supply planner

Run from the project folder in PowerShell using Python 3.12. Skip the first two commands if the environment is installed.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open [the dashboard](http://127.0.0.1:8501). Run tests with `.\.venv\Scripts\python.exe -m pytest -q`.

The app runs offline and loads the supplied workbook automatically. **Data source** accepts another workbook with the same columns or a separate demonstration. Use **Scope** to select sites and **Scenario** to test an order, reserve or supplier delay. No action is executed.

## Assumptions

- Use the latest closing stock and seven calendar days of customer orders. At least four observed days are required. Missing orders stay missing. The P101 surge is already reflected in orders.
- Only confirmed, dated receipts count before daily demand. Supplier share does not establish delayed quantity. Later receipts cannot undo missed demand.
- DOC-012 implies 4 October 2026 at the latest. Verify quantity, site and date. An included order sets a minimum for that day's demand. An additional order is added once. Priority units ship first on the due date.
- Transfers assume immediate dispatch and protect the donor’s minimum balance less the entered reserve. Confirm the required reserve and approval. Backup costs use the latest delivered standard price for the same quantity, excluding freight. Confirm capacity and arrival.

## Forecast check

For P101 at WH-WEST and WH-NORTH, four weekly holdouts during 1–28 September covered 56 site-days. The seven-day mean had **6.02 units/day MAE** and **23.4% WAPE**. The 28-day mean and prior-week methods had MAEs of 6.16 and 7.05. During the surge week the forecast fell short by 15.71 units/day west and 13.57 north.
