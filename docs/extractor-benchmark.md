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
The request discovery tests seed an explicit route and start a pasted
ticket with no configured sources or map file. The model corpus used
`/stock/ord_124`. The browser fixture uses `/stock/north/items/ord_124`.
Both serve the same HTML and JavaScript through the Python stock handler.
The model score uses the path from the corpus only.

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

## Decision

Keep static extraction optional for configured repositories. Skip automatic
source discovery when planning without repositories. Keep explicit saved map
lookups available. Browser observations, locator caching and the evidence
journal work independently of the static route index.

| Across three trials | With static context | Without |
| --- | ---: | ---: |
| Expected ticket and path pairs found | 114/114 | 114/114 |
| Additional paths | 21 | 28 |
| Expected pairs as a share of returned pairs | 84.4% | 80.3% |
| Input tokens, including cache hits | 416,661 | 320,660 |
| Output tokens | 5,061 | 4,662 |
| Wall time | 42 s | 37 s |

All additional paths were on Wayline. They count as extra review work,
even if a path is plausible. Static context reduced that work in each pair
at a cost of 96,001 more input tokens overall. Stockroom found all eight
expected pairs without extras in every trial. No static route was necessary
for either application to reach full recall.

Keep the TS, C#, Playwright and OpenAPI extractors together for now. The
experiment varied the route excerpts as a group and cannot attribute the
smaller review set to an individual extractor. It measured discovery only.
It did not measure browser execution, requirement coverage or verdict
quality. Raw trial captures and answer keys stay local.
