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

## Step 2: The threadpool limit + CPU work and the GIL

    - This machine: Python 3.14.4, GIL enabled, 12 cores, default
      threadpool 40 (anyio.to_thread.current_default_thread_limiter()).
    - New routes:
        /sync-ping    plain def, instant (needs a thread from the SAME pool)
        /cpu-async    async def + cpu_work()             CPU on the loop
        /cpu-thread   def + cpu_work()                   CPU in a thread
        /cpu-process  async def + run_in_executor(process pool, cpu_work)
      cpu_work = a pure Python loop, 15M additions, ~0.85 s. Module level
      so the process pool can pickle it.
    - Process pool: ProcessPoolExecutor(max_workers=4) created in lifespan,
      shut down after yield.
    - load_test_step2.py:  python load_test_step2.py [base URL]
    - Result, real uvicorn on 8767:
      A) 50 x /sync at once (each sleeps 1 s in a def route)
           total 2.1 s | 40 finished in ~1 s, 10 in ~2 s
           /ping 20 ms  /sync-ping 831 ms
         -> only 40 threads: requests 41-50 WAIT for a free thread. And
            /sync-ping, which does nothing, waited 0.8 s because it is a def
            route too and needs a thread. The async /ping didn't care.
      B) 4 x CPU work at once
           /cpu-async    total 3.5 s, one after another   /ping 3253 ms
           /cpu-thread   total 3.3 s, all 4 end at ~3 s   /ping  250 ms
           /cpu-process  total 1.2 s, all 4 in ~1 s       /ping    3 ms
    - Why:
        cpu-async    CPU on the event loop = the time.sleep freeze again:
                     nothing to await, the loop is busy for 3.5 s.
        cpu-thread   the loop is free, BUT the GIL (Global Interpreter
                     Lock) lets only ONE thread run Python bytecode at a
                     time. 4 threads take turns -> 4 x 0.85 = ~3.3 s, the
                     same as one after another; no speed-up at all. /ping
                     still slowed to 250 ms: the loop thread also has to
                     wait for the GIL (threads switch every 5 ms).
        cpu-process  each process has its own interpreter and its own GIL
                     -> 4 cores really work in parallel. The loop only
                     awaits the result -> /ping 3 ms.
    - Why threads DO help with I/O (Step 1 /sync) but not CPU: a thread
      waiting on I/O (sleep, socket, file) RELEASES the GIL. Pure Python
      computing holds it. (C code like numpy, hashlib, bcrypt often
      releases it too.)
    - Lessons from getting the measurement right:
        1. First run: /cpu-process was SLOWER than threads (1.7 s, 2.7 s).
           ProcessPoolExecutor starts workers lazily, one per job, and on
           Windows each start re-imports the app (~1 s). Fix: start all 4
           in lifespan:
             await asyncio.gather(*[loop.run_in_executor(pool, cpu_work, 0) for _ in range(4)])
           -> 1.2 s. Starting processes is expensive: keep a pool alive.
        2. My test server ran without --reload, so the first rerun still
           used the old loop size. Always check what's actually running.
    - Raising the threadpool limit (for many sync calls):
        anyio.to_thread.current_default_thread_limiter().total_tokens = 100
      More threads = more memory, and still no help for CPU work.
    - Decision table:
        I/O, async library        async def + await              best
        I/O, sync-only library    def route / run_in_threadpool  limit 40
        CPU-heavy, short          process pool (run_in_executor)
        CPU-heavy, long (> secs)  a task queue: Celery / RQ / arq worker,
                                  return 202 + job id, client polls
        Python 3.13+ free-threaded build (3.13t/3.14t) removes the GIL,
        still experimental for most libraries.

    Simple version: which one to use
    - Two kinds of work:
        WAITING      asking another computer (API, database, Redis) and
                     waiting for the answer
        CALCULATING  the CPU doing hard work (big loops, resizing images)
    - Threads: Python can have MANY threads, but only ONE can run Python
      code at a time (the GIL). One uvicorn process =
        1 main thread      runs the event loop (all async def routes)
        + up to 40 threads helper threads for plain def routes
      A thread that is WAITING lets go of the GIL -> 40 threads can wait
      at the same time (40 requests done in ~1 s in our test). A thread
      that is CALCULATING keeps the GIL -> threads take turns, no speed-up.
    - 1. async def + await  (waiting, the library supports await)
         The request waits, the server helps other users. Best option.
         Use cases:
           call a payment / partner API with httpx
           read or write the cache in Redis (redis.asyncio)
           query the database with an async driver (asyncpg, async SQLAlchemy)
           WebSocket chat: many users connected, waiting for messages
           API gateway calling 3 services and combining them (asyncio.gather)
           sending push notifications / webhooks to many places
    - 2. normal def  (waiting, but the library has no await)
         FastAPI gives it to a helper thread; max 40, then users queue.
         Use cases:
           upload / download a file to AWS S3 with boto3
           call an old API with requests
           normal (sync) SQLAlchemy Session, like TodoApp
           a company SDK that only has a sync version
           reading a file from disk
    - 3. process pool  (calculating, short: under ~2 s)
         Other copies of Python on other CPU cores, each with its own GIL
         -> they really work at the same time.
         Use cases:
           resize / compress an uploaded profile photo
           hash a password with bcrypt on sign-up / login
           make a small PDF (invoice, receipt)
           parse a big CSV / Excel upload
           a small machine-learning prediction
           risk score / loan EMI schedule with heavy maths
    - 4. task queue, Celery  (calculating or long work: seconds to hours)
         Don't make the user wait: put the job in a queue (Celery with
         RabbitMQ or Redis), answer at once "got it, job id 123" (202),
         a separate worker does it, the user checks later.
         Use cases:
           monthly bank statement / report generation
           converting / compressing a video
           sending 10,000 emails or SMS
           nightly jobs: reconciliation, data cleanup, backups
           training an ML model
           processing a big uploaded file ("processing..." -> done later)
           anything that must RETRY if it fails (e.g. a payment webhook)
    - Memory trick:
        Waiting  + async library    -> async def + await
        Waiting  + sync library     -> def
        Thinking + quick            -> process pool
        Thinking or slow + big job  -> Celery queue
