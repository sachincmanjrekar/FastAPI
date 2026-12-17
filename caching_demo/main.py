import asyncio
import json
import os
import time
from contextlib import asynccontextmanager

import redis.asyncio as redis
from fastapi import FastAPI, HTTPException

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
CACHE_TTL_SECONDS = 60  # A cached product lives 60 s, then Redis deletes it

redis_client = redis.from_url(REDIS_URL, decode_responses=True)  # bytes -> str

# Fake "database": a dict, and every read takes 1 second (a slow query)
PRODUCTS = {
    1: {"id": 1, "name": "Laptop", "price": 75000},
    2: {"id": 2, "name": "Phone", "price": 30000},
    3: {"id": 3, "name": "Headphones", "price": 2500},
}


async def get_product_from_db(product_id: int) -> dict | None:
    await asyncio.sleep(1)  # Simulate a slow query (await: other requests still run)
    return PRODUCTS.get(product_id)


@asynccontextmanager
async def lifespan(_app: FastAPI):  # FastAPI passes the app; not needed here
    yield                            # the app runs here
    await redis_client.aclose()     # shutdown: close the Redis connections


app = FastAPI(lifespan=lifespan)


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
    key = f"product:{product_id}"

    cached = await redis_client.get(key)              # 1) look in the cache
    if cached is not None:                            # HIT
        product = json.loads(cached)                  # str -> dict
        source = "cache"
    else:                                             # MISS
        product = await get_product_from_db(product_id)  # 2) slow DB read
        if product is None:
            raise HTTPException(status_code=404, detail="Product not found")
        await redis_client.set(key, json.dumps(product), ex=CACHE_TTL_SECONDS)  # 3) store, with TTL
        source = "db"

    return {
        "product": product,
        "source": source,
        "time_ms": elapsed_ms(start),
        "ttl_seconds_left": await redis_client.ttl(key),  # Seconds until Redis deletes the key
    }

