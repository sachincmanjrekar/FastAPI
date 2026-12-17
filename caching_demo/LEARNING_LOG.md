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

## Step 2: Invalidation + the race

    - Problem: price changes in the DB, the cache still has the old one
      -> users see the wrong price until the TTL runs out.
    - New: PUT /products/{id} {"price": ...}?invalidate=none|delete|double
      (three modes to compare them). Writes the DB FIRST (source of
      truth), then deals with the cache.
    - Why DELETE the key and not SET the new value? Two writers at the
      same time: SETs can land in the other order -> the older value
      wins. DELETE can't be "out of order": the next read loads the
      latest from the DB.
    - get_product_from_db now copies the row BEFORE the 1 s wait: a real
      query reads the row at one moment, the result arrives later.
    - Results (real server on 8766 + Redis):
        A) no invalidation:  PUT 80000 -> GET says 75000 from cache,
                             stale for 60 more seconds
        B) delete:           PUT 81000 -> GET 81000 from db (1013 ms),
                             then cache (1.5 ms)
        C) THE RACE, single delete:
             t=0.0 reader misses, reads the DB (old price 81000)
             t=0.4 writer: DB = 82000, cache deleted
             t=1.0 reader stores the OLD 81000 in the cache
             -> GET right after: 81000 from cache; 2 s later: still 81000
                (stale until the TTL, 60 s)
        D) same race, DOUBLE delete:
             right after: 82000 (stale), 2 s later: 83000 from db -> fixed
    - The race, in one line: a slow reader that read BEFORE the update
      writes AFTER the delete.
    - Delayed double delete: delete now, and again after the slowest
      possible read (DOUBLE_DELETE_DELAY = 1.5 > 1 s). Done in a
      background task so the user doesn't wait:
        task = asyncio.create_task(delete_later(key, DOUBLE_DELETE_DELAY))
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
      asyncio keeps only a WEAK reference to a task -> one nobody holds
      can be garbage-collected before it finishes. Hence the set.
    - Still a window: stale for up to 1.5 s (D showed it). Other fixes:
        TTL                  always: the safety net, bounds every bug
        versioning           store a version with the value; never let
                             an older version overwrite a newer one
        CDC                  delete the key from the DB's change log
                             (Debezium / outbox) after the commit:
                             works even when another service writes the DB
        lease (Facebook      a miss gets a token; the write-back is
         memcache paper)     refused if the key was deleted meanwhile
    - Other patterns, to compare:
        cache-aside     app reads cache, fills on miss (ours). Most common.
        write-through   app writes cache + DB together; reads always hit
                        but writes are slower; cache holds unread data
        write-behind    write the cache, DB later (async). Fast, but data
                        can be lost if the cache dies
    - Browser check in /docs:
        1st try: GET, PUT 90000 (none), GET -> got 90000 from db. The last
          GET came 74 s after the first one -> the key had already expired
          (TTL 60) -> fresh DB read. The TTL safety net, by accident.
        2nd try, all within 60 s:
          PUT 90000 invalidate=none   (06:35:09 GMT) DB = 90000
          GET  -> price 75000, source=cache, ttl 22  -> STALE
          PUT 90000 invalidate=delete (06:35:52 GMT) key deleted
          GET  -> price 90000, source=db, 1004.6 ms, ttl 60 -> FRESH

![PUT 90000 with invalidate=none: the DB changes, the cache doesn't](screenshots/step2-put-none-90000.png)

![GET right after: 75000 from the cache, stale (DB says 90000)](screenshots/step2-get-stale-75000-from-cache.png)

![PUT 90000 with invalidate=delete: the key is deleted](screenshots/step2-put-delete-90000.png)

![GET after the delete: 90000 from the DB, fresh, cached again with TTL 60](screenshots/step2-get-fresh-90000-from-db.png)

## Step 3: Stampede (thundering herd) + a Redis lock

    - Problem: a POPULAR key expires. 100 requests arrive in the same
      moment, all MISS, all go to the DB -> 100 identical slow queries at
      once. On a real site: the DB falls over exactly when traffic peaks.
    - Counter: db_reads += 1 in get_product_from_db; GET /stats shows it
      (?reset=true sets it back to 0).
    - New endpoint GET /products/{id}/safe = cache-aside + a lock:
        loop:
          GET key -> HIT? return it
          SET lock:product:1 <my token> NX EX 5   (NX = only if Not eXists)
            won  -> double-check the cache, read DB, SET cache, release lock
            lost -> someone else is loading: sleep 50 ms, check again
          waited > 3 s -> give up waiting, read the DB myself
    - Why each detail:
        NX              exactly ONE request wins the lock (atomic in Redis)
        EX 5            the lock frees itself if its holder crashes
                        (no lock held forever)
        token (uuid4)   release only MY lock: if I was slow and my lock
                        expired, someone else holds it now; deleting it
                        would let a 3rd loader in
        Lua script      "if get == my token then del": GET + DEL as two
                        commands would race; inside Redis it's atomic
        double-check    the previous holder may have filled the cache
                        between my GET and my SET NX
        3 s deadline    never hang a user because a holder died
    - Result, real server on 8766 + Redis, key deleted, 100 requests at once:
        /products/1        DB reads: 100   sources: db 100
        /products/1/safe   DB reads: 1     sources: db 1, cache 99
      All 200 OK, no lock left behind (EXISTS lock:product:1 -> 0).
    - Trade-off: waiters poll Redis every 50 ms (extra Redis traffic) and
      wait for the holder's DB read. Latency for a few, but the DB gets 1
      query instead of 100.
    - Other stampede fixes, to know:
        TTL jitter        ex=60 + random(0..10): keys cached together don't
                          all expire together
        early refresh     refresh a hot key BEFORE it expires (e.g. when
                          TTL < 10 s, or probabilistic "XFetch")
        stale-while-      serve the old value, refresh in the background
         revalidate       (users never wait; data a bit stale)
        single-flight     in-process: one asyncio Future per key, other
                          requests await it. No Redis needed, but per
                          process: 4 workers = 4 DB reads, the lock = 1

## Step 4: Redis down -> fall back to the DB

    - Problem: if Redis is down, redis_client.get() raises -> the endpoint
      returns 500. The cache is an OPTIMISATION but became a single point
      of failure.
    - Fix 1, short timeouts on the client:
        redis.from_url(REDIS_URL, decode_responses=True,
                       socket_timeout=0.5, socket_connect_timeout=0.5)
      Without them a HUNG Redis (not refusing, just not answering) makes
      every request hang. With them: at most 0.5 s lost, then fall back.
    - Fix 2, wrappers that never raise:
        async def cache_get(key) -> tuple[str | None, bool]:
            try:
                return await redis_client.get(key), True
            except RedisError as exc:
                logger.warning("cache GET failed (%s), falling back to the DB", exc)
                return None, False
      cache_set the same. GET /products/{id} uses them: Redis down = a
      miss, the DB answers, nothing is cached, source "db (cache down)".
    - Result (real server on 8766; docker stop ws-redis / docker start):
        Redis UP    /products/1       200 source=db                 1022 ms
        Redis DOWN  /products/1       200 source=db (cache down)    1525 ms
                                      (0.5 s connect timeout + 1 s DB)
                    /products/1/safe  500 (not wrapped: the contrast)
        Redis back  /products/1       200 source=cache, ttl 54
      Log: WARNING cache GET failed (Timeout connecting to server)
    - Surprise: after the restart the key was still there with its TTL.
      docker stop sends SIGTERM -> Redis saves an RDB snapshot on shutdown
      and loads it on start. (Never rely on it: a crash loses data since
      the last snapshot. A cache must be rebuildable.)
    - The danger this creates: Redis down -> EVERY request goes to the DB
      -> the stampede of Step 3 for all keys at once. Protect the DB:
        circuit breaker   after N failures stop calling Redis for 30 s
                          (don't pay the 0.5 s timeout on every request),
                          then try again ("half-open")
        local cache       a small in-process LRU in front, catches the
                          hottest keys while Redis is away
        load shedding     rate-limit / return 503 early rather than let
                          the DB fall over
        monitoring        alert on cache hit ratio dropping, not only on
                          Redis being down
    - Not done: /safe (the lock needs Redis; with Redis down it should
      skip the lock and read the DB, same wrappers).
    - Browser check in /docs (port 8000):
        07:20:28 Redis up     /products/1       200 db, 1009 ms, ttl 60
        (docker stop ws-redis)
        07:21:15 Redis down   /products/1       200 "db (cache down)", 1515 ms, ttl null
        07:21:43 Redis down   /products/1/safe  500 Internal Server Error
        (docker start ws-redis)
        07:22:29 Redis back   /products/1       200 db, 1036 ms, ttl 60 (the old
                                                key had expired at 07:21:28)
                 Redis back   /products/1/safe  200 cache, 1.1 ms
      The app reconnected to Redis by itself; no restart needed.

![Redis up: from the DB, cached with TTL 60](screenshots/step4-redis-up-db.png)

![Redis down: still 200, source "db (cache down)", 1515 ms, ttl null](screenshots/step4-redis-down-200-cache-down.png)

![Redis down: /safe is not wrapped -> 500](screenshots/step4-redis-down-safe-500.png)

![Redis back: cached again with TTL 60](screenshots/step4-redis-back-db-ttl60.png)

![Redis back: /safe works again, from the cache](screenshots/step4-redis-back-safe-cache.png)
