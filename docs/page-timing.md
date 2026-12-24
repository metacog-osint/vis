# Page timing

Measured 24 Dec 2026 against https://vis.theintelligence.company/ in clean headless Chrome (Playwright, 1280x900,
device scale factor 2.5, fresh browser context per run, three runs, 3 s idle after load). A MessageChannel
heartbeat summed main-thread blocks longer than 50 ms.

| Run | Load event (ms) | DOMContentLoaded (ms) | First contentful paint (ms) | Transfer (KB) | Requests | Main-thread blocked (ms) |
|-----|-----------------|-----------------------|-----------------------------|---------------|----------|--------------------------|
| 1   | 575             | 537                   | 1692                        | 229           | 20       | 349                      |
| 2   | 584             | 576                   | 504                         | 229           | 20       | 212                      |
| 3   | 551             | 544                   | 480                         | 228           | 20       | 212                      |

The first run's first contentful paint includes a cold connection. The weather map loads only when it is opened, so
it is not part of these numbers.
