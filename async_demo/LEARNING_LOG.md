## Project: Async demo (FastAPI)

    - Folder: C:\Users\scman\Documents\fastapi\async_demo, branch
      async-demo (from main).
    - Venv: ..\fastapienv.
    - Run:
        cd C:\Users\scman\Documents\fastapi\async_demo
        ..\fastapienv\Scripts\activate
        uvicorn main:app --reload

## Step 1: Blocking vs non-blocking vs sync routes

    - The same 1-second wait, three ways:
        /async-blocking     async def + time.sleep(1)          WRONG
        /async-nonblocking  async def + await asyncio.sleep(1)  RIGHT
        /sync               def + time.sleep(1)                 OK (threadpool)
        /ping               async def, instant: is the server responsive?
    - Why:
        async def runs ON the event loop (one thread). time.sleep blocks
        that thread -> NOTHING else on the server runs.
        await asyncio.sleep gives control back to the loop while waiting.
        A plain def route is run by FastAPI in a threadpool (anyio,
        40 threads by default) -> blocking there only blocks that thread.
    - ruff caught the bug: ASYNC251 "Async functions should not call
      time.sleep". Kept on purpose with  # noqa: ASYNC251.
      -> linters can catch blocking calls in CI.
    - Result, real uvicorn on 8767; 5 requests at once + a /ping 0.1 s later:
        /async-blocking     total 5.1 s | each 1.0 2.0 3.0 4.1 5.1 | /ping 5026 ms
        /async-nonblocking  total 1.0 s | each 1.0 1.0 1.0 1.0 1.0 | /ping   10 ms
        /sync               total 1.0 s | each 1.0 1.0 1.0 1.0 1.0 | /ping    3 ms
      async-blocking: requests run ONE AT A TIME (1, 2, 3, 4, 5 s), and
      even /ping, which does nothing, waited 5 s. One bad route froze the
      whole server.
    - Real-life versions of time.sleep in async def:
        requests.get(...)            -> httpx.AsyncClient
        sync DB driver / Session     -> async driver / AsyncSession, or a def route
        open().read() on big files   -> aiofiles / run_in_threadpool
        bcrypt / heavy CPU work      -> threadpool or process pool
        boto3 (sync)                 -> aioboto3, or run_in_threadpool
    - Rule: in async def, everything slow must be awaited. If a library is
      sync-only, use a def route or await run_in_threadpool(func, ...).
    - load_test.py added to the project (the same script), so it can be
      re-run:  python load_test.py  [base URL, default http://127.0.0.1:8000]
    - My run, on port 8000 in the terminal:
        /async-blocking     total 5.0 s | each 1.0 2.0 3.0 4.0 5.0 | /ping 3905 ms
        /async-nonblocking  total 1.0 s | each 1.0 1.0 1.0 1.0 1.0 | /ping    5 ms
        /sync               total 1.0 s | each 1.0 1.0 1.0 1.0 1.0 | /ping    3 ms
      /ping 3905 ms here vs 5026 ms before: ping was sent at 0.1 s and
      served at ~4.0 s, i.e. between the 4th and 5th blocked request. The
      loop picks the next ready task whenever it gets control back; ping
      just has to wait until then. Either way: seconds, for a route that
      does nothing.

![load_test.py: async-blocking 5.0 s and /ping 3905 ms; nonblocking and sync 1.0 s, ping 5 ms / 3 ms](screenshots/step1-load-test.png)
