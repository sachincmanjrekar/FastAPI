## Project: Caching demo (FastAPI + Redis)

    - Folder: C:\Users\scman\Documents\fastapi\caching_demo, branch
      caching-demo (from main).
    - Venv: ..\fastapienv (fastapi, uvicorn, redis-py 8.2.1).
    - Redis: Docker container ws-redis (redis:7, port 6379), the same one
      as the WebSocket chat.
    - Run:
        cd C:\Users\scman\Documents\fastapi\caching_demo
        ..\fastapienv\Scripts\activate
        uvicorn main:app --reload

## Step 1: Cache-aside + TTL

    - A fake "database": a PRODUCTS dict, and every read takes 1 s
      (await asyncio.sleep(1)) = a slow query.
    - GET /products/{id}/nocache  baseline, always the DB.
    - GET /products/{id}          cache-aside:
        1) look in Redis (key "product:{id}")
        2) MISS -> read the DB
        3) store it in Redis with a TTL:
           await redis_client.set(key, json.dumps(product), ex=CACHE_TTL_SECONDS)
      Redis stores strings -> json.dumps on the way in, json.loads out.
      The response shows source (cache / db), time_ms, ttl_seconds_left.
    - Cache-aside = the APP manages the cache (reads it, fills it on a
      miss). Redis knows nothing about the DB.
    - TTL (ex=60): Redis deletes the key after 60 s -> stale data can
      live at most 60 s, and unused keys don't fill memory.
    - Result:
        /nocache            ~1005 ms every time
        1st cached request  MISS, 1037 ms (DB + SET)
        next requests       HIT, 1.6 ms / 1.0 ms, TTL counting down
        id 99               404, nothing cached
      Redis keys: product:1, product:2.
    - Browser check, /docs -> GET /products/1:
        1st Execute (06:26:02 GMT)  source=db,    time_ms=1030.7, ttl_seconds_left=60
        2nd Execute (06:26:34 GMT)  source=cache, time_ms=1,      ttl_seconds_left=29
      32 s apart -> TTL went 60 -> 29: Redis counts down by itself and
      deletes the key at 0 (then TTL product:1 -> -2 = key gone).

![1st call: MISS, from the DB, 1030.7 ms, TTL 60](screenshots/step1-miss-db-1030ms.png)

![2nd call 32 s later: HIT, from Redis, 1 ms, TTL 29](screenshots/step1-hit-cache-1ms.png)
