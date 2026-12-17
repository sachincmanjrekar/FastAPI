# Step 2: threadpool limit + CPU work / GIL. Start the server first:
#   uvicorn main:app --reload        then:   python load_test_step2.py
import asyncio
import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


async def timed(client, path):
    start = time.perf_counter()
    await client.get(BASE + path)
    return time.perf_counter() - start


async def run(client, path, n, pings=("/ping",)):
    async def late(p):
        await asyncio.sleep(0.2)                  # while the n requests are running
        return await timed(client, p)

    start = time.perf_counter()
    results = await asyncio.gather(*[timed(client, path) for _ in range(n)], *[late(p) for p in pings])
    total = time.perf_counter() - start
    slow, ping_times = results[:n], results[n:]
    buckets = {}
    for x in slow:
        buckets[round(x)] = buckets.get(round(x), 0) + 1
    finished = ", ".join(f"{c} in ~{s} s" for s, c in sorted(buckets.items()))
    pings_txt = "  ".join(f"{p} {t * 1000:.0f} ms" for p, t in zip(pings, ping_times, strict=True))
    print(f"{path:<13} x{n:<3} total {total:4.1f} s | finished: {finished:<22} | {pings_txt}")


async def main():
    limits = httpx.Limits(max_connections=200)
    async with httpx.AsyncClient(timeout=60, limits=limits) as client:
        await client.get(BASE + "/ping")
        print("A) threadpool limit: 50 x /sync (each sleeps 1 s in a def route)")
        await run(client, "/sync", 50, pings=("/ping", "/sync-ping"))
        print()
        print("B) CPU work (~0.85 s each), 4 at once")
        for path in ["/cpu-async", "/cpu-thread", "/cpu-process"]:
            await run(client, path, 4)


asyncio.run(main())
