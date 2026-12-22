# Supply planner

Run from the project folder in PowerShell using Python 3.12. If `.venv` already exists, start with the dependency install.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open [the dashboard](http://127.0.0.1:8501).

The app runs offline and loads only `IIT_Supply_Chain_Hackathon_Dataset 1.xlsx`. Keep it beside `app.py`. Use **Scope** to select sites and **Scenario** to test an order, reserve or supplier delay. No action is executed.

## Assumptions

- Use the latest closing stock and a [LightGBM regressor](https://lightgbm.readthedocs.io/en/stable/pythonapi/lightgbm.LGBMRegressor.html) per product and warehouse. It predicts each of the next seven days from the weekday, forecast horizon and past customer orders. It trains on past data only. With fewer than 28 usable training dates, use the seven-day mean. Fewer than four observed order days in the latest week blocks the forecast. Missing orders stay missing.
- Only confirmed, dated receipts count before daily demand. Supplier share does not establish delayed quantity. Later receipts cannot undo missed demand.
- DOC-012 implies 4 October 2026 at the latest. Verify quantity, site and date. An included order sets a minimum for that day's demand. An additional order is added once. Priority units ship first on the due date.
- Transfers assume immediate dispatch and protect the donor’s minimum balance less the entered reserve. Confirm the required reserve and approval. Backup costs use the latest delivered standard price for the same quantity, excluding freight. Confirm capacity and arrival.

## Forecast check

For P101 at WH-WEST and WH-NORTH, four rolling holdouts from 1–28 September 2026 covered 56 matched site-days. LightGBM recorded **6.07 units/day MAE** and **23.6% WAPE**. The seven-day mean had 6.02 MAE and 23.4% WAPE. During the surge week, LightGBM underpredicted by 16.14 units/day west and 13.14 north.

The current seven-day forecast is 222 units at WH-WEST and 209 at WH-NORTH. The baseline projects no shortage before accounting for any additional priority order.
