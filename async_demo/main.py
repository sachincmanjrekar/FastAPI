import asyncio
import time

from fastapi import FastAPI

app = FastAPI()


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
