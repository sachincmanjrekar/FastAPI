# Fires 5 requests at once at each slow route, plus a /ping 0.1 s later,
# and prints how long everything took. Start the server first:
#   uvicorn main:app --reload        then:   python load_test.py
import asyncio
import sys
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


async def timed(client, path):
    start = time.perf_counter()
    await client.get(BASE + path)
    return time.perf_counter() - start


async def scenario(client, path):
    async def late_ping():
        await asyncio.sleep(0.1)                  # ping while the 5 are running
        return await timed(client, "/ping")

    start = time.perf_counter()
    *slow, ping = await asyncio.gather(*[timed(client, path) for _ in range(5)], late_ping())
    total = time.perf_counter() - start
    each = " ".join(f"{x:.1f}" for x in sorted(slow))
    print(f"{path:<20} 5 at once -> total {total:4.1f} s | each: {each} | /ping took {ping * 1000:6.0f} ms")


async def main():
    async with httpx.AsyncClient(timeout=30) as client:
        await client.get(BASE + "/ping")          # warm up the connection
        for path in ["/async-blocking", "/async-nonblocking", "/sync"]:
            await scenario(client, path)


asyncio.run(main())
