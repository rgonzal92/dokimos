# Stockroom benchmark cases

Start each arm with a new server and an empty browser profile. Use
`/stock/north/items/ord_124`. The server uses Python's standard library and
the page uses browser APIs directly.

| ID | Scenario | Evidence |
| --- | --- | --- |
| STOCK-101 | Open the item in the north stockroom | Spare filters and initial quantity 12 |
| STOCK-102 | Save quantity 30, then reopen the item | Successful PATCH and quantity 30 after reload |
| STOCK-103 | Attempt quantity 31 | HTTP 422, visible range message, and quantity 12 after reload from a fresh server |
| STOCK-104 | Request an export as the default user | HTTP 403 and the visible Supervisor access required message |
