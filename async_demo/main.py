import asyncio
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI

CPU_LOOPS = 15_000_000  # about 0.85 s of pure Python CPU work on this machine


def cpu_work(n: int = CPU_LOOPS) -> int:
    # Pure CPU: no I/O, nothing to await. Module level so a process pool
    # can pickle it and run it in another process.
    total = 0
    for i in range(n):
        total += i
    return total


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Step 2B: worker PROCESSES for CPU work, each with its own GIL
    app.state.process_pool = ProcessPoolExecutor(max_workers=4)
    # Workers start lazily, one per job, and starting one costs ~1 s on
    # Windows (it re-imports the app). Start all 4 now, not during requests.
    loop = asyncio.get_running_loop()
    await asyncio.gather(*[loop.run_in_executor(app.state.process_pool, cpu_work, 0) for _ in range(4)])
    yield
    app.state.process_pool.shutdown()


app = FastAPI(lifespan=lifespan)


# Step 1: the same 1-second wait, written three ways.

@app.get("/async-blocking")
async def async_blocking():
    # WRONG: time.sleep blocks the whole thread. In an async def route that
    # thread is the EVENT LOOP -> every other request on this server freezes.
    time.sleep(1)  # noqa: ASYNC251 -- on purpose; ruff catches this bug in CI
    return {"route": "async def + time.sleep"}


@app.get("/async-nonblocking")
async def async_nonblocking():
    # RIGHT: await hands control back to the event loop while waiting ->
    # other requests run in the meantime.
    await asyncio.sleep(1)
    return {"route": "async def + await asyncio.sleep"}


@app.get("/sync")
def sync_route():
    # Plain def: FastAPI runs it in a THREADPOOL, not on the event loop ->
    # blocking here is OK (up to the pool size, see Step 2).
    time.sleep(1)
    return {"route": "def + time.sleep (threadpool)"}


@app.get("/ping")
async def ping():
    # Instant. Used to measure: is the server still responsive?
    return {"pong": True}


# Step 2A: the threadpool has a LIMIT (40 threads by default).

@app.get("/sync-ping")
def sync_ping():
    # Instant, but a plain def: it needs a free thread from the SAME pool
    return {"pong": True}


# Step 2B: CPU-bound work and the GIL.

@app.get("/cpu-async")
async def cpu_async():
    # WRONG: CPU work on the event loop = the same freeze as time.sleep
    cpu_work()
    return {"route": "async def + CPU work (blocks the loop)"}


@app.get("/cpu-thread")
def cpu_thread():
    # Threadpool: the loop stays free, BUT the GIL lets only one thread run
    # Python code at a time -> 4 requests take ~4x as long, no parallelism
    cpu_work()
    return {"route": "def + CPU work (threads, one GIL)"}


@app.get("/cpu-process")
async def cpu_process():
    # Process pool: each process has its own interpreter and its own GIL
    # -> real parallelism on several cores. The loop just awaits the result.
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(app.state.process_pool, cpu_work)
    return {"route": "async def + process pool (parallel)"}
