# Static extractor discovery benchmark

Three matched pairs used Wayline FLEET-101–109 at revision `67588a2` and the
synthetic Python and vanilla JavaScript Stockroom cases STOCK-101–104.
Each arm read the same source and ticket descriptions. The baseline also
received saved Dokimos Trace excerpts for extracted routes. The other arm
received an unavailable-map message. The trials used independent read-only
Codex sessions on the existing ChatGPT subscription with the same model
(`gpt-6.2-sol`) and low effort. API credentials were excluded. The second
pair ran without static evidence first.

## Offline extraction

| Application | Static routes | Symbols | Links |
| --- | ---: | ---: | ---: |
| Wayline | 11 | 489 | 617 |
| Stockroom | 0 | 6 | 5 |

The offline no-map control has no static records. The Stockroom browser
test starts with a runtime map containing no routes. It records a passing
observation with a screenshot and passive counts on a real Python server.
The request discovery test also seeds an explicit route without static
sources configured.

## Paired model discovery

Count each route once per ticket under the exact ticket and route identity.
The held-out Wayline key has 30 route identities. The Stockroom key has four
UI routes and four corresponding API paths. Score additional paths independently.

| Pair | Static evidence | Route recall | Additional paths | Input tokens | Cached input tokens | Output tokens | Wall time |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | With | 38/38 | 8 | 128,383 | 100,996 | 1,656 | 15 s |
| 1 | Without | 38/38 | 9 | 146,057 | 123,103 | 1,673 | 14 s |
| 2 | With | 38/38 | 7 | 125,465 | 96,993 | 1,727 | 13 s |
| 2 | Without | 38/38 | 9 | 87,517 | 65,540 | 1,461 | 12 s |
| 3 | With | 38/38 | 6 | 162,813 | 123,590 | 1,678 | 14 s |
| 3 | Without | 38/38 | 10 | 87,086 | 70,581 | 1,528 | 11 s |

Static evidence reduced additional Wayline paths from 28 to 21 across the
three trials. It added no route recall and used more total input tokens
in this sample. Stockroom had full recall with no additional paths in all
trials.

Retain the existing extractors for configured repositories. They supply
source links and test context that route recall alone does not measure.
The paired trials measured discovery. They did not drive the browser, verify
each requirement or measure end-to-end verdict quality. A full execution
comparison is needed before retiring extractors on the strength of this
result. Raw trial captures and answer keys stay local.
