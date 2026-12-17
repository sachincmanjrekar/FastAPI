import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

import redis.asyncio as redis
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from redis.exceptions import RedisError

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
CACHE_TTL_SECONDS = 60  # A cached product lives 60 s, then Redis deletes it
# Step 2: the second delete must come AFTER the slowest possible DB read (1 s)
DOUBLE_DELETE_DELAY = 1.5
# Step 3: stampede protection
LOCK_TTL_SECONDS = 5     # the lock frees itself even if its holder crashes
LOCK_WAIT_SECONDS = 3    # a waiter gives up after this and reads the DB itself
LOCK_POLL_SECONDS = 0.05 # how often a waiter re-checks the cache

# Step 4: short timeouts. Without them a hung Redis makes EVERY request hang;
# with them a dead Redis costs at most 0.5 s, then we fall back to the DB.
redis_client = redis.from_url(
    REDIS_URL,
    decode_responses=True,       # bytes -> str
    socket_timeout=0.5,
    socket_connect_timeout=0.5,
)
logger = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal

# Fake "database": a dict, and every read takes 1 second (a slow query)
PRODUCTS = {
    1: {"id": 1, "name": "Laptop", "price": 75000},
    2: {"id": 2, "name": "Phone", "price": 30000},
    3: {"id": 3, "name": "Headphones", "price": 2500},
}


db_reads = 0  # Step 3: how many times we hit the DB (shown by GET /stats)


async def get_product_from_db(product_id: int) -> dict | None:
    global db_reads
    db_reads += 1
    # A real query reads the row at ONE moment and the result arrives later.
    # So: copy the row NOW, then wait. (Step 2's race depends on this.)
    row = PRODUCTS.get(product_id)
    result = dict(row) if row else None
    await asyncio.sleep(1)  # Simulate a slow query (await: other requests still run)
    return result


async def update_product_in_db(product_id: int, price: int):
    await asyncio.sleep(0.1)  # a write takes a little time too
    PRODUCTS[product_id] = {**PRODUCTS[product_id], "price": price}


def cache_key(product_id: int) -> str:
    return f"product:{product_id}"


# asyncio keeps only a WEAK reference to tasks: a task nobody holds can be
# garbage-collected before it finishes. Keep them here until they're done.
background_tasks: set[asyncio.Task] = set()


async def delete_later(key: str, delay: float):
    await asyncio.sleep(delay)
    await redis_client.delete(key)


@asynccontextmanager
async def lifespan(_app: FastAPI):  # FastAPI passes the app; not needed here
    yield                            # the app runs here
    await redis_client.aclose()     # shutdown: close the Redis connections


app = FastAPI(lifespan=lifespan)


# Step 4: the cache is OPTIONAL. If Redis fails, log it and carry on as a
# miss; the DB still answers. Never let the cache take the endpoint down.
async def cache_get(key: str) -> tuple[str | None, bool]:
    try:
        return await redis_client.get(key), True
    except RedisError as exc:
        logger.warning("cache GET failed (%s), falling back to the DB", exc)
        return None, False


async def cache_set(key: str, value: str):
    try:
        await redis_client.set(key, value, ex=CACHE_TTL_SECONDS)
    except RedisError as exc:
        logger.warning("cache SET failed (%s), not cached", exc)


def elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


@app.get("/products/{product_id}/nocache")
async def get_product_nocache(product_id: int):
    # Baseline: always goes to the DB
    start = time.perf_counter()
    product = await get_product_from_db(product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"product": product, "source": "db", "time_ms": elapsed_ms(start)}


@app.get("/products/{product_id}")
async def get_product(product_id: int):
    # Cache-aside: 1) look in Redis  2) on a miss, read the DB  3) store it in Redis
    start = time.perf_counter()
    key = cache_key(product_id)

    cached, cache_up = await cache_get(key)           # 1) look in the cache
    if cached is not None:                            # HIT
        product = json.loads(cached)                  # str -> dict
        source = "cache"
    else:                                             # MISS
        product = await get_product_from_db(product_id)  # 2) slow DB read
        if product is None:
            raise HTTPException(status_code=404, detail="Product not found")
        if cache_up:
            await cache_set(key, json.dumps(product))     # 3) store, with TTL
        source = "db" if cache_up else "db (cache down)"

    return {
        "product": product,
        "source": source,
        "time_ms": elapsed_ms(start),
        "ttl_seconds_left": await redis_client.ttl(key) if cache_up else None,  # Seconds until Redis deletes the key
    }


class PriceUpdate(BaseModel):
    price: int


@app.put("/products/{product_id}")
async def update_product(product_id: int, body: PriceUpdate, invalidate: str = "delete"):
    # invalidate = "none" | "delete" | "double", to compare the three
    if product_id not in PRODUCTS:
        raise HTTPException(status_code=404, detail="Product not found")
    key = cache_key(product_id)

    await update_product_in_db(product_id, body.price)   # 1) the DB first (source of truth)

    if invalidate in ("delete", "double"):
        # 2) DELETE the key, don't SET the new value: the next read reloads it
        #    from the DB. (Two writers SETting at once can leave the older one.)
        await redis_client.delete(key)
    if invalidate == "double":
        # 3) Delete AGAIN later: removes an old value that a slow reader put
        #    back after our first delete (the race). Don't make the user wait.
        task = asyncio.create_task(delete_later(key, DOUBLE_DELETE_DELAY))
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)

    return {"product": PRODUCTS[product_id], "invalidate": invalidate}


# ---------- Step 3: stampede protection ----------

# Delete the lock ONLY if it is still ours. GET + DEL as two commands would
# race (the lock could expire and be taken by someone else in between), so
# both run inside Redis as one Lua script = atomic.
RELEASE_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


@app.get("/products/{product_id}/safe")
async def get_product_safe(product_id: int):
    # Cache-aside + a lock: on a miss, only ONE request reloads from the DB;
    # the others wait a little and re-check the cache
    start = time.perf_counter()
    key = cache_key(product_id)
    lock_key = f"lock:{key}"
    token = str(uuid.uuid4())                     # proves the lock is mine
    deadline = time.monotonic() + LOCK_WAIT_SECONDS

    while True:
        cached = await redis_client.get(key)
        if cached is not None:                    # HIT (maybe filled by the lock holder)
            return {"product": json.loads(cached), "source": "cache", "time_ms": elapsed_ms(start)}

        # SET NX = only if the key does Not eXist -> exactly one request wins
        if await redis_client.set(lock_key, token, nx=True, ex=LOCK_TTL_SECONDS):
            try:
                # Double-check: the previous holder may have filled the cache
                # between our GET and our SET NX
                cached = await redis_client.get(key)
                if cached is not None:
                    return {"product": json.loads(cached), "source": "cache", "time_ms": elapsed_ms(start)}
                product = await get_product_from_db(product_id)
                if product is None:
                    raise HTTPException(status_code=404, detail="Product not found")
                await redis_client.set(key, json.dumps(product), ex=CACHE_TTL_SECONDS)
                return {"product": product, "source": "db", "time_ms": elapsed_ms(start)}
            finally:
                await redis_client.eval(RELEASE_LOCK, 1, lock_key, token)

        if time.monotonic() > deadline:
            # Holder is too slow or died: don't hang the user, read the DB
            product = await get_product_from_db(product_id)
            if product is None:
                raise HTTPException(status_code=404, detail="Product not found")
            return {"product": product, "source": "db (lock wait timed out)", "time_ms": elapsed_ms(start)}

        await asyncio.sleep(LOCK_POLL_SECONDS)    # someone else is loading: wait


@app.get("/stats")
async def stats(reset: bool = False):
    global db_reads
    reads = db_reads
    if reset:
        db_reads = 0
    return {"db_reads": reads}
