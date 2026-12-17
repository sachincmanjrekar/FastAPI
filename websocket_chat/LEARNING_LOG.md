## Project: WebSocket Chat (FastAPI)

    - Interview prep: the JD asks for "WebSockets and real-time backend
      integrations". A standalone FastAPI app in its own folder; TodoApp is
      not touched.
    - New branch from main in the FastAPI repo:
        cd C:\Users\scman\Documents\fastapi
        git checkout -b websocket-chat main
    - Folder layout:
        fastapi/
        ├── TodoApp/           <- untouched
        └── websocket_chat/    <- this project
            └── main.py
    - Why FastAPI and not Django: FastAPI runs on ASGI and supports
      WebSockets out of the box (@app.websocket). Django needs Django
      Channels (channels + daphne, ASGI, consumers, routing, Redis channel
      layer).

## Venv and VS Code interpreter

    - The repo's venv fastapienv already has fastapi, uvicorn and websockets
      (fastapinv and fastenv are empty venvs).
    - Uvicorn needs the websockets package to accept WebSocket connections;
      without it the /ws connection fails.
    - Red underline under "from fastapi import ..." = VS Code was using
      anaconda3, which has no fastapi. Fix:
        Ctrl+Shift+P -> Python: Select Interpreter -> Enter interpreter path...
        C:\Users\scman\Documents\fastapi\fastapienv\Scripts\python.exe
    - Run:
        cd C:\Users\scman\Documents\fastapi
        fastapienv\Scripts\activate
        cd websocket_chat
        uvicorn main:app --reload

## Step 1: Echo WebSocket

    - main.py, the server side:
        from fastapi import FastAPI, WebSocket, WebSocketDisconnect
        from fastapi.responses import HTMLResponse

        app = FastAPI()

        @app.websocket("/ws")
        async def websocket_endpoint(websocket: WebSocket):
            await websocket.accept()                 # complete the handshake
            try:
                while True:                          # connection stays open
                    data = await websocket.receive_text()
                    await websocket.send_text(f"Echo: {data}")
            except WebSocketDisconnect:              # browser tab closed / refreshed
                print("Client disconnected")
    - @app.websocket("/ws") = a WebSocket route, like @app.get for HTTP.
      WebSocket is the connection object (like Request for HTTP).
    - accept() = the handshake. The browser sends GET /ws with the header
      Upgrade: websocket; the server answers 101 Switching Protocols. From
      then on it is not HTTP anymore: one open, full-duplex (both sides can
      send any time) TCP connection.
    - while True: unlike a REST endpoint, the function does not return after
      one reply. It lives as long as the connection.
    - await receive_text() does not block the server: while this client is
      silent, the event loop serves other clients. This is why async matters
      for real-time.
    - WebSocketDisconnect is raised when the client goes away (tab closed or
      refreshed).
    - The browser client (the html string, served by GET /):
        const ws = new WebSocket("ws://localhost:8000/ws");  // open ONE connection
        ws.onmessage = (event) => { ... };                    // server pushed something
        ws.send(input.value);                                 // send on the same connection
      ws:// = plain WebSocket, wss:// = over TLS (like http / https).
    - GET / returns the page:
        @app.get("/")
        async def get():
            return HTMLResponse(html)
    - HTTP vs WebSocket:
        HTTP       request -> response, then done; only the client starts
        WebSocket  one connection stays open; the server can push any time
    - Checked with a Python client:
        send "hello"  -> "Echo: hello"
        server log:   "WebSocket /ws" [accepted], connection open
    - In the browser (F12 -> Network), two requests:
        localhost   200  document    normal HTTP GET for the page, done in 314 ms
        ws          101  websocket   the handshake; Time = "Pending"
    - "Pending" = the connection is still open. An HTTP request finishes and
      gets a time; a WebSocket stays open until the tab closes.
    - Initiator (index):11 = opened by line 11 of the page, the
      new WebSocket("ws://localhost:8000/ws") line.

![DevTools Network: localhost 200, ws 101 websocket Pending](screenshots/step1-devtools-ws-101.png)

    - Sent "hi" -> the page shows "Echo: hi". Click the ws row -> Messages
      tab, the frames on the open connection:
        ⬆ hi         Length 2   client -> server (green)
        ⬇ Echo: hi   Length 8   server -> client
    - Two messages, no new rows in the request list: both went over the same
      ws connection, no new HTTP request.

![DevTools ws -> Messages: hi up, Echo: hi down](screenshots/step1-devtools-ws-messages.png)

    - The localhost row -> Headers, the page itself is plain HTTP:
        Request Method   GET
        Status Code      200 OK
        Content-Type     text/html; charset=utf-8   (HTMLResponse)
        Content-Length   787                        (the html string)
        Server           uvicorn
    - The page is served once over HTTP; after that, all messages go over the
      WebSocket.

![DevTools localhost -> Headers: GET 200 OK, text/html, Server uvicorn](screenshots/step1-devtools-page-headers.png)

## Step 2: Broadcast chat with a ConnectionManager

    - Step 1 could only answer the client that sent the message: the server
      had no list of connections. Step 2 keeps one.
    - main.py:
        class ConnectionManager:
            # Keeps every open connection of THIS server process in memory
            def __init__(self):
                self.active_connections: list[WebSocket] = []

            async def connect(self, websocket: WebSocket):
                await websocket.accept()                   # complete the handshake
                self.active_connections.append(websocket)

            def disconnect(self, websocket: WebSocket):
                self.active_connections.remove(websocket)

            async def send_personal_message(self, message: str, websocket: WebSocket):
                await websocket.send_text(message)         # only to this one client

            async def broadcast(self, message: str):
                for connection in self.active_connections:  # to every open tab
                    await connection.send_text(message)

        manager = ConnectionManager()  # One shared instance for the whole app
    - manager is created once at module level -> every connection lands in
      the same list.
    - The route now takes an id in the path, like a normal path parameter
      (FastAPI converts it to int):
        @app.websocket("/ws/{client_id}")
        async def websocket_endpoint(websocket: WebSocket, client_id: int):
            await manager.connect(websocket)
            await manager.broadcast(f"user-{client_id} joined the chat")
            try:
                while True:                                # connection stays open
                    data = await websocket.receive_text()
                    await manager.send_personal_message(f"You wrote: {data}", websocket)
                    await manager.broadcast(f"user-{client_id} says: {data}")
            except WebSocketDisconnect:                    # tab closed / refreshed
                manager.disconnect(websocket)              # remove it BEFORE broadcasting
                await manager.broadcast(f"user-{client_id} left the chat")
    - Order on disconnect: remove first, then broadcast. Broadcasting first
      would try to send to the closed socket -> error.
    - The page: each tab picks a random id and connects to /ws/<id>:
        const clientId = Math.floor(Math.random() * 1000);
        const ws = new WebSocket(`ws://localhost:8000/ws/${clientId}`);
    - Checked with two Python clients (A = /ws/1, B = /ws/2):
        A connects     A <- user-1 joined the chat
        B connects     A, B <- user-2 joined the chat
        A sends hello  A <- You wrote: hello          (personal)
                       A, B <- user-1 says: hello     (broadcast)
        B closes       A <- user-2 left the chat
    - In the browser, one tab (user-525), sent "hi". The ws row is named
      "525" (the URL is /ws/525). Messages tab: one frame up, two down,
      ~1 ms apart:
        ⬆ hi                  2    sent by the tab
        ⬇ You wrote: hi       13   send_personal_message, only to this tab
        ⬇ user-525 says: hi   17   broadcast, to everyone

![Chat, one tab: user-525 joined, You wrote: hi, user-525 says: hi; DevTools Messages](screenshots/step2-chat-one-tab-messages.png)

    - Second user = the same page opened again: tab 1 at localhost:8000
      (user-525), tab 2 at 127.0.0.1:8000 (user-749). Same server; each page
      load opens its own WebSocket -> active_connections holds 2.
    - Tab 2 sent "mate"; tab 2 shows "You wrote: mate" + "user-749 says: mate".
    - DevTools still on tab 1 (row 525), two new frames it received:
        ⬇ user-749 joined the chat   12:21:46   broadcast when tab 2 connected
        ⬇ user-749 says: mate        12:21:55   broadcast of tab 2's message
    - Tab 1 did NOT get "You wrote: mate": send_personal_message went only to
      tab 2. Personal vs broadcast in one picture.

![Tab 2 user-749 sent mate; DevTools on tab 1 shows user-749 joined + user-749 says: mate](screenshots/step2-chat-two-tabs-broadcast.png)

    - Limit: active_connections lives in the memory of ONE server process.
      With 3 servers behind a load balancer, a user on server 1 does not get
      messages from a user on server 2. Fix: every server publishes incoming
      messages to Redis Pub/Sub and subscribes to the same channel, then
      broadcasts to its own local connections; sticky sessions at the load
      balancer keep a client on the same server.

## Step 3: JWT auth on the WebSocket

    - Step 2 problem: anyone could open /ws/525 and claim to be user 525.
      Now the user logs in over HTTP, gets a JWT, and the WebSocket only
      accepts a valid token. Same JWT pattern as TodoApp/routers/auth.py
      (python-jose, HS256, username in "sub").
    - main.py, the token part:
        from datetime import UTC, datetime, timedelta
        from jose import JWTError, jwt

        SECRET_KEY = "websocket-demo-secret"  # Demo only; a real app reads it from an env var
        ALGORITHM = "HS256"
        TOKEN_MINUTES = 30

        USERS = {"alice": "alice123", "bob": "bob123"}  # Demo; a real app: DB + bcrypt (like TodoApp)

        def create_access_token(username: str) -> str:
            expires = datetime.now(UTC) + timedelta(minutes=TOKEN_MINUTES)
            return jwt.encode({"sub": username, "exp": expires}, SECRET_KEY, algorithm=ALGORITHM)

        def get_username_from_token(token: str | None) -> str | None:
            if not token:
                return None
            try:
                payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])  # Checks signature AND exp
            except JWTError:
                return None
            return payload.get("sub")
    - jwt.decode checks the signature (forged?) and exp (expired?); either
      failing -> JWTError -> None.
    - ruff (UP017) asked for datetime.UTC instead of timezone.utc (same
      thing, Python 3.11+).
    - Login is a normal HTTP POST:
        class LoginRequest(BaseModel):
            username: str
            password: str

        @app.post("/login")
        async def login(body: LoginRequest):
            if USERS.get(body.username) != body.password:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong username or password")
            return {"access_token": create_access_token(body.username), "token_type": "bearer"}
    - The WebSocket route takes the token as a query parameter and checks it
      BEFORE accept():
        @app.websocket("/ws")
        async def websocket_endpoint(websocket: WebSocket, token: str | None = None):
            username = get_username_from_token(token)     # token comes from ?token=...
            if username is None:
                # Reject BEFORE accept(): the handshake fails, no connection is opened
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return

            await manager.connect(websocket)
            await manager.broadcast(f"{username} joined the chat")
            ...                                           # same loop as Step 2, with username
    - Why the token is in the URL and not an Authorization header: the
      browser's new WebSocket() API can't set headers.
    - close() before accept() -> the client gets HTTP 403 instead of 101; no
      connection is ever opened. In the browser, onclose shows code 1006
      (closed abnormally: it never opened).
    - The username now comes from the signed token's "sub", not from the
      URL -> can't be faked.
    - The page: Login does fetch("/login") -> gets access_token -> opens
        new WebSocket(`ws://${location.host}/ws?token=${token}`)
      "Connect with a bad token" opens /ws?token=bad-token.
    - Checked with curl + two Python clients:
        POST /login alice/nope       -> 401 {"detail":"Wrong username or password"}
        POST /login alice/alice123   -> 200 {"access_token":"eyJhbGciOi...","token_type":"bearer"}
        WebSocket /ws (no token)     -> rejected, HTTP 403
        WebSocket /ws?token=bad      -> rejected, HTTP 403
        alice + bob, real tokens     -> accepted; "bob says: hi alice" reaches alice;
                                        bob closes -> alice <- "bob left the chat"
    - Server log shows the token in plain text:
        "WebSocket /ws?token=eyJhbGciOiJIUzI1NiIs..." [accepted]
      Query strings get logged by servers, proxies and load balancers. That
      is the trade-off of a token in the URL. Ways around it: short-lived
      tokens or a one-time ticket, token in the first message after
      accept(), a cookie (sent with the handshake), and always wss:// in
      production.
    - In the browser, bad token: "Closed, code 1006"; DevTools on
      ws?token=bad-token -> "Error during WebSocket handshake: Unexpected
      response code: 403".

![Bad token: Closed, code 1006; DevTools: handshake error 403](screenshots/step3-bad-token-403.png)

    - Login as alice -> "Connected", "alice joined the chat". The request list
      shows the order: localhost (page) -> login (fetch POST) ->
      ws?token=eyJhbGciOi... (the JWT is visible in the URL).

![alice logged in: Connected, alice joined; requests localhost, login, ws?token=bad-token, ws?token=eyJ...](screenshots/step3-alice-login-connected.png)

    - Tab 2 (127.0.0.1:8000) as bob -> "Connected", "bob joined the chat".

![bob logged in on tab 2: Connected, bob joined the chat](screenshots/step3-bob-connected.png)

    - Tab 2, wrong password -> "Login failed: 401" (a failed login opens no
      WebSocket). Alice's Messages: bob joined the chat 12:29:53, bob left
      the chat 12:30:29 (bob's WebSocket closed, e.g. a tab reload ->
      WebSocketDisconnect -> broadcast).

![Wrong password: Login failed 401; alice's Messages: alice joined, bob joined, bob left](screenshots/step3-wrong-password-401-bob-left.png)

## Step 4: Two servers, Redis Pub/Sub

    - Step 2/3 problem: active_connections lives in ONE server's memory.
      With 2 servers, alice on server A never sees bob on server B. Fix:
      every server publishes chat messages to a Redis channel and subscribes
      to it; Redis delivers each message to every server, and each server
      broadcasts to its own tabs.
    - Setup:
        Docker Desktop started (engine 29.9.2)
        docker run -d --name ws-redis -p 6379:6379 redis:7
        docker exec ws-redis redis-cli ping      -> PONG
        fastapienv: pip install redis            -> redis-py 8.2.1
    - main.py, settings from env vars:
        import redis.asyncio as redis

        SERVER_NAME = os.getenv("SERVER_NAME", "A")
        REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
        CHANNEL = "chat"  # Every server publishes to and subscribes to this one channel

        redis_client = redis.from_url(REDIS_URL, decode_responses=True)  # bytes -> str
    - redis.asyncio = the async client, does not block the event loop.
    - Publish instead of broadcast:
        async def publish(message: str):
            # Instead of broadcasting directly: send to Redis -> every server gets it
            await redis_client.publish(CHANNEL, message)
    - A listener runs in the background on every server, Redis -> local tabs:
        async def redis_listener():
            pubsub = redis_client.pubsub()
            await pubsub.subscribe(CHANNEL)
            async for message in pubsub.listen():
                if message["type"] == "message":         # skip the "subscribe" confirmation
                    await manager.broadcast(message["data"])
    - lifespan starts and stops it (the modern @app.on_event("startup")):
        @asynccontextmanager
        async def lifespan(_app: FastAPI):  # FastAPI passes the app; not needed here
            task = asyncio.create_task(redis_listener())  # start: subscribe to Redis
            yield                                          # the app runs here
            task.cancel()                                  # stop: end the listener
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await redis_client.aclose()

        app = FastAPI(lifespan=lifespan)
      asyncio.create_task = the listener runs next to the request handling,
      on the same event loop. (_app: Pylance flagged "app is not accessed".)
    - broadcast made safe, because the listener calls it now:
        async def broadcast(self, message: str):
            for connection in list(self.active_connections):  # a copy; the list can change while we await
                try:
                    await connection.send_text(message)
                except Exception:  # A dead socket must not stop the others
                    self.disconnect(connection)
      Without the try, one dead socket would crash the listener -> no more
      chat on that server.
    - The route: personal messages still go directly; chat goes to Redis:
        await manager.connect(websocket)
        await manager.send_personal_message(f"Connected to server {SERVER_NAME}", websocket)
        await publish(f"{username} joined the chat (server {SERVER_NAME})")
        ...
            await manager.send_personal_message(f"You wrote: {data}", websocket)
            await publish(f"{username} says: {data} (via server {SERVER_NAME})")
        except WebSocketDisconnect:
            manager.disconnect(websocket)              # remove it BEFORE publishing
            await publish(f"{username} left the chat (server {SERVER_NAME})")
    - Run two servers, two terminals:
        $env:SERVER_NAME="A"; uvicorn main:app --port 8000 --reload
        $env:SERVER_NAME="B"; uvicorn main:app --port 8001 --reload
    - Login is still required (Step 3): no token -> no WebSocket.
    - Both servers have the same SECRET_KEY, so a token from server A is
      valid on server B: JWT is stateless, no shared session store needed.
    - Checked with two test servers (A on 8765, B on 8766), alice on A, bob on B:
        bob (B) sends "hi alice"   alice@A <- bob says: hi alice (via server B)
        alice (A) sends "hi bob"   bob@B   <- alice says: hi bob (via server A)
        bob closes                 alice@A <- bob left the chat (server B)
        redis-cli pubsub numsub chat -> 3 (the two test servers + uvicorn on 8000)
    - In the browser, alice on localhost:8000 (server A), bob on
      127.0.0.1:8001 (server B). Alice's Messages:
        ⬇ alice joined the chat (server A)        13:02:19
        ⬇ bob joined the chat (server B)          13:02:31   from the other server
        ⬆ hi                                      13:02:45.158
        ⬇ You wrote: hi                           .159       personal, direct
        ⬇ alice says: hi (via server A)           .160       A -> Redis -> A, ~2 ms
        ⬇ bob says: how are you (via server B)    13:03:10   B -> Redis -> A
      The red "login" in the list = a failed login attempt before the
      successful one.

![alice on server A gets bob's join and message from server B through Redis](screenshots/step4-two-servers-redis-alice-on-A.png)

    - Redis Pub/Sub is fire-and-forget: a server that is down when a message
      is published misses it, and there is no history. For delivery
      guarantees / history: Redis Streams or Kafka.

## Step 5: pytest for the WebSocket

    - New file websocket_chat/test_chat.py. pytest 9.1.1 and httpx were
      already in fastapienv.
    - The fixture replaces Redis, the same idea as override_get_db in
      TodoApp/test/utils.py (swap the real dependency for a test one):
        @pytest.fixture
        def client(monkeypatch):
            # No Redis in tests: publish goes straight to this server's tabs,
            # and the Redis listener does nothing (like override_get_db in TodoApp)
            async def fake_publish(message: str):
                await main.manager.broadcast(message)

            async def fake_listener():
                pass

            monkeypatch.setattr(main, "publish", fake_publish)
            monkeypatch.setattr(main, "redis_listener", fake_listener)

            with TestClient(main.app) as test_client:  # "with" runs the lifespan
                yield test_client
            main.manager.active_connections.clear()     # clean state for the next test
    - monkeypatch.setattr replaces a function for one test only; pytest puts
      the real one back after the test.
    - It works because the route and lifespan look up publish /
      redis_listener by name when they run -> they find the fakes.
    - with TestClient(...) runs the lifespan (startup + shutdown); without
      "with" it doesn't.
    - The WebSocket test API: a real WebSocket to the app in memory, no
      server, no network:
        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_text() == "Connected to server A"
            assert ws.receive_text() == "alice joined the chat (server A)"
            ws.send_text("hi")
            assert ws.receive_text() == "You wrote: hi"
            assert ws.receive_text() == "alice says: hi (via server A)"
    - Rejected connection:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/ws"):
            pass
        assert exc.value.code == 1008                 # WS_1008_POLICY_VIOLATION
      In tests the code is 1008 (the one we pass to close()); a real browser
      sees HTTP 403 and onclose 1006. Same rejection, different layer.
    - ruff SIM117: two nested with -> one with, contexts separated by a comma.
    - Two users in one test:
        with client.websocket_connect(f"/ws?token={alice_token}") as alice:
            alice.receive_text()                              # Connected to server A
            alice.receive_text()                              # alice joined

            with client.websocket_connect(f"/ws?token={bob_token}") as bob:
                assert alice.receive_text() == "bob joined the chat (server A)"
                bob.receive_text()                            # Connected to server A
                bob.receive_text()                            # bob joined

                bob.send_text("hi alice")
                assert bob.receive_text() == "You wrote: hi alice"     # personal: only bob
                assert alice.receive_text() == "bob says: hi alice (via server A)"

            # bob's "with" ended -> his socket closed -> alice is told
            assert alice.receive_text() == "bob left the chat (server A)"
    - The 6 tests:
        test_login_ok                     right password -> 200, token_type bearer
        test_login_wrong_password         wrong password -> 401 + detail
        test_ws_rejected_without_token    no token  -> WebSocketDisconnect, code 1008
        test_ws_rejected_with_bad_token   bad token -> code 1008
        test_ws_send_and_receive          connect, join, send hi, You wrote + says
        test_ws_broadcast_to_other_user   bob's message reaches alice, You wrote only
                                          to bob, bob leaves -> alice is told
    - Ran once with the ws-redis container stopped: 6 passed -> the tests
      don't need Redis. Redis started again after.
    - Run:
        cd C:\Users\scman\Documents\fastapi\websocket_chat
        ..\fastapienv\Scripts\activate
        pytest test_chat.py -v
      -> 6 passed in 0.64s

![pytest test_chat.py -v: 6 passed in 0.64s](screenshots/step5-pytest-6-passed.png)

## Step 6a: Heartbeat + reaping dead connections

    - Branch websocket-step6, created from main.
    - Problem: a client can die WITHOUT sending a close frame (laptop lid
      closed, Wi-Fi dropped, tab frozen). TCP doesn't notice for minutes;
      the server keeps the socket, keeps broadcasting to it, nobody is told
      "bob left". A load balancer / proxy may also cut an idle connection
      (e.g. idle timeout 60 s) -> the browser sees a close it didn't expect.
    - Fix: an application-level heartbeat, both directions:
        browser -> "__ping__" every 5 s       proves the client is alive
        server  -> "__pong__"                 proves the server is alive
        server: no message for 15 s  -> close the socket, code 4000
        browser: no pong for 15 s    -> close it itself, code 4002
    - Settings (main.py):
        PING, PONG = "__ping__", "__pong__"
        HEARTBEAT_TIMEOUT = 15   # seconds of silence before the server drops a client
        REAPER_INTERVAL = 5      # how often the reaper looks for silent clients
    - ConnectionManager remembers when each socket last spoke:
        self.last_seen: dict[WebSocket, float] = {}   # socket -> time of its last message

        def touch(self, websocket: WebSocket):
            # monotonic(): a clock that never jumps back (NTP, DST), right for durations
            self.last_seen[websocket] = time.monotonic()

        def silent_connections(self, timeout: float) -> list[WebSocket]:
            now = time.monotonic()
            return [ws for ws, seen in self.last_seen.items() if now - seen > timeout]
    - disconnect() is now safe to call twice. Before, broadcast() could
      remove a dead socket and then the route's except removed it again ->
      list.remove() raised ValueError. Now three places can clean up the
      same socket (broadcast, reaper, route):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.last_seen.pop(websocket, None)
    - The route: ANY message touches last_seen; a ping gets a pong and is
      not broadcast:
        data = await websocket.receive_text()
        manager.touch(websocket)               # any message proves it is alive
        if data == PING:
            await manager.send_personal_message(PONG, websocket)
            continue                           # a heartbeat is not a chat message
    - The reaper, a second background task next to the Redis listener:
        async def heartbeat_reaper():
            while True:
                await asyncio.sleep(REAPER_INTERVAL)
                for websocket in manager.silent_connections(HEARTBEAT_TIMEOUT):
                    manager.disconnect(websocket)          # stop broadcasting to it right away
                    with contextlib.suppress(Exception):   # the socket may already be broken
                        await websocket.close(code=4000, reason="heartbeat timeout")
      lifespan now starts and cancels a list of tasks [redis_listener,
      heartbeat_reaper].
    - Flow when bob goes silent:
        reaper: bob silent > 15 s -> disconnect + close(4000)
        bob's route: receive_text() raises WebSocketDisconnect(code=4000)
        -> except: disconnect again (no-op) -> publish "bob left" -> Redis
        -> every server -> alice sees "bob left the chat"
      The route stays the ONE place that announces "left".
    - Browser: setInterval(heartbeat, 5000) in onopen, clearInterval in
      onclose; "__pong__" only updates lastPong, not shown in the list;
      a "Pause heartbeat" button fakes a frozen client.
    - Why our own ping when Uvicorn already pings? Uvicorn sends
      protocol-level ping frames (ws_ping_interval=20, ws_ping_timeout=20
      by default) and the browser answers them automatically. That keeps
      the TCP link and proxies alive, but:
        * browser JavaScript can't send or see ping frames -> the client
          can't tell that the SERVER is gone; the app-level pong can
        * it proves the TCP link, not that the tab's JS is still running
    - Tests (8 passed in 0.99s): two new ones
        test_ping_gets_pong_and_is_not_broadcast
        test_silent_client_is_closed_by_reaper   HEARTBEAT_TIMEOUT=0.2,
                                                 REAPER_INTERVAL=0.05 -> 0.24 s
      Lesson: first try patched the timings INSIDE the test -> 5.65 s. The
      fixture had already started the lifespan, so the reaper was already
      in asyncio.sleep(5) with the old value. New fixture
      fast_heartbeat_client patches BEFORE TestClient starts the app.
    - Live check, real uvicorn on 8765 + Redis, two Python clients:
        bob    t= 1.0s got: Connected to server A
        bob    t=17.4s CLOSED code=4000 reason='heartbeat timeout'
        alice  t=17.4s got: bob left the chat (server A)
        alice  t=26.0s still open after 25 s of pinging
      server log:
        bob disconnected, code 4000
        alice disconnected, code 1000
      17.4 s = 15 s timeout + up to 5 s until the reaper's next round.
    - Browser test, what went wrong (and what it taught):
      1. Docker was not running -> Redis down. Bob logged in, got
         "Connected to server A", then closed 1006. publish("bob joined")
         raised redis ConnectionError -> the handler crashed -> socket
         dropped without a close frame -> 1006. publish() is BEFORE the
         try, so the socket was never cleaned up (the reaper would get it).
      2. Started Docker; still no "joined" in either tab.
         PUBSUB NUMSUB chat -> 0. redis_listener had died at startup when
         Redis was down; nothing restarts it. Publishing works, nobody
         listens -> messages lost. Fix here: restart uvicorn. Real fix:
         retry loop with backoff around the listener + a health check.
      3. Alice paused her heartbeat and got 4002 "no pong from server"
         instead of 4000. Bug in my JS: pause stopped the pings, so pongs
         stopped too, and the client's own pong check (20 s tick) beat the
         server reaper (15-20 s). A frozen tab runs no JS at all, so pause
         now skips the whole heartbeat():
             if (!heartbeatOn) return;

![Bug: alice paused the heartbeat and closed herself with 4002 before the reaper ran](screenshots/step6a-bug-alice-4002-no-pong.png)

![Redis listener dead: bob is connected but no "joined" messages arrive](screenshots/step6a-redis-listener-dead-no-joined.png)

    - After restarting uvicorn (listener back) + the JS fix: bob paused his
      heartbeat -> reaped by the server -> alice sees "bob left the chat",
      and alice stays Connected because her pings keep going.

![Fixed: bob paused his heartbeat, the server reaped him, alice sees "bob left" and stays connected](screenshots/step6a-bob-reaped-alice-sees-left.png)

## Step 6b: Reconnect + replay missed messages (Redis Streams)

    - Problem: after 6a a dropped client just shows "Closed". It should
      come back by itself AND get what it missed. Pub/Sub can't help:
      it is fire-and-forget, a message nobody is subscribed to is gone.
    - Pub/Sub -> Redis Stream "chat:stream". A stream is an append-only
      log; every entry gets an ID "<milliseconds>-<sequence>":
        XADD   chat:stream MAXLEN ~ 1000 * text "..."   store + get an ID
        XREAD  BLOCK 5000 STREAMS chat:stream <last_id> wait for new ones
        XRANGE chat:stream (<last_id> +                 everything AFTER an ID
      "(" = exclusive start. MAXLEN ~ = approximate trim (cheap), keeps
      ~1000 entries so the stream doesn't grow forever.
    - publish():
        await redis_client.xadd(STREAM, {"text": text}, maxlen=STREAM_MAXLEN, approximate=True)
    - redis_listener(): XREAD with NO consumer group -> every server reads
      every message (fan-out, same as Pub/Sub). Starts at "$" (= from now
      on), then continues from the last ID it read, so nothing is skipped
      between two XREAD calls:
        last_id = "$"
        while True:
            response = await redis_client.xread({STREAM: last_id}, block=5000)
            for _stream, entries in response:
                for entry_id, fields in entries:
                    last_id = entry_id
                    await manager.broadcast(chat(entry_id, fields["text"]))
      (A consumer group would be the opposite: each message to ONE
      consumer = a work queue, like a RabbitMQ queue with competing workers.)
    - Wire format is JSON now, because chat messages carry an ID:
        {"type": "chat", "id": "1797...-0", "text": "...", "replay": false}
        {"type": "info", "text": "Connected to server A"}   only this tab, no ID
        {"type": "pong"}
    - The client keeps lastId (shown on the page). On reconnect:
        ws://host/ws?token=...&last_id=1797484529889-0
      The server validates it (regex ^\d+-\d+$); garbage -> no replay.
    - The race: replay awaits (XRANGE, sends). Meanwhile a live broadcast
      can arrive for the same socket:
        - add the socket to live AFTER replay -> messages in between LOST
        - add it BEFORE replay -> live msg 3 arrives before replayed 1, 2
          -> out of order, and maybe twice
      Fix: add it before, but mark it replaying; broadcast() puts its
      messages in a buffer:
        if connection.state.replaying:
            connection.state.buffer.append(message)
            continue
      replay(): 1) send history from XRANGE, 2) flush the buffer, skipping
      IDs replay already sent, 3) replaying = False. Between "buffer is
      empty" and "replaying = False" there is no await -> on one event
      loop nothing can run in between -> no gap, no duplicate, in order.
    - Stream IDs compared as numbers, not strings ("10-0" > "9-0" is False
      as text):
        tuple(map(int, a.split("-"))) > tuple(map(int, b.split("-")))
    - Browser: reconnect with exponential backoff + jitter:
        delay = min(30 s, 1 s * 2^attempt) * random(0.5..1.0)
      jitter: after a server restart 10,000 clients must not all retry in
      the same millisecond (thundering herd). attempt resets in onopen,
      give up after 10. No retry on 1008 (bad token) or when we chose to
      leave. "Go offline / Go online" button to demo replay.
    - Known limit: rejecting a token before accept() gives the browser
      1006, not 1008, so an EXPIRED token looks like a network drop -> the
      client retries 10 times for nothing. Real fix: refresh the token
      before reconnecting, or accept then close with 4001.
    - Tests: 11 passed in 1.20s. The fake stream is a Python list;
      read_history is monkeypatched like publish. New:
        test_reconnect_replays_missed_messages   bob offline, alice writes,
                                                 bob back with last_id ->
                                                 2 replayed (replay=True),
                                                 then "bob joined" live
        test_bad_last_id_is_ignored              last_id=garbage -> no crash
        test_live_message_during_replay_...      the race: history 1, 2;
                                                 live 2, 3 land mid-replay
                                                 -> sent 1, 2, 3 exactly once
    - Live check, real uvicorn + Redis:
        bob goes OFFLINE, last_id=1797484529889-0
        alice sends "msg 1 / msg 2 while bob away"
        bob RECONNECTS with last_id=1797484529889-0
          bob <- info  Connected to server A
          bob <- chat  bob left the chat               replay=True
          bob <- chat  alice says: msg 1 while bob away replay=True
          bob <- chat  alice says: msg 2 while bob away replay=True
          bob <- chat  bob joined the chat             replay=False (live)

    - Browser test, first try: only "info" messages arrived (Connected,
      You wrote), no "joined"/"says", last_id stayed "-". Checked Redis:
        XLEN chat:stream -> 32, "hi mate" was there  -> XADD works
        CLIENT LIST      -> no client running XREAD  -> listener dead
      The worker had reloaded at 10:45:12 and its redis_listener task died
      SILENTLY: an exception in a create_task() task is only printed when
      the task is garbage-collected, and we keep it in the tasks list.
      Same lesson as 6a, second time. Fix, the listener never dies:
        while True:
            try:
                response = await redis_client.xread({STREAM: last_id}, block=5000)
                ...
            except Exception:
                logger.exception("redis_listener failed, retrying in 1 s")
                await asyncio.sleep(1)
      logger = logging.getLogger("uvicorn.error") -> shows in the uvicorn
      terminal. last_id is kept across retries -> nothing skipped once
      Redis is back. CancelledError is not an Exception -> shutdown still
      cancels it. After the reload: CLIENT LIST shows cmd=xread again.

![Listener dead: bob only gets "info" messages, no chat, last_id stays -](screenshots/step6b-listener-dead-only-info.png)

    - Second try: works. Bob Go offline -> alice "hi", "how are you" ->
      bob Go online -> "(missed) bob left", "(missed) alice says: hi",
      "(missed) alice says: how are you", then "bob joined" live. Both tabs
      end on the same last_id 1797485015429-0.

![Alice: live messages, last_id from the stream](screenshots/step6b-alice-live.png)

![Bob: after Go online, the 3 missed messages are replayed, then live again](screenshots/step6b-bob-replayed-missed.png)

    - Found while testing: alice's tab (hidden, we were looking at bob's)
      left and rejoined EVERY 60 s. Stream timestamps:
        10:55:01 alice left   10:55:03 alice joined
        10:56:01 alice left   10:56:02 alice joined   ... every minute
      Cause: browsers throttle JS timers in hidden tabs (down to about
      once a minute). setInterval(heartbeat, 5000) ran once a minute ->
      no pings, no pongs -> her own check closed with 4002 -> reconnect
      + replay ("(missed) alice left") -> repeat. Design flaw: the CLIENT
      timer drives the heartbeat. Fix (not done yet): reverse it like
      Socket.IO v4 -- the server sends ping, the client answers in
      onmessage (message events still reach hidden tabs).

![Bob sees alice leave and rejoin every minute](screenshots/step6b-bob-sees-alice-loop.png)

![Alice's tab: each minute Connected, (missed) alice left, alice joined -- replay working, heartbeat throttled](screenshots/step6b-alice-loop-replayed.png)

## Step 6c: Draining and capacity (explained, not coded)

    Part 1: Draining = deploy without dropping users
    - HTTP requests last milliseconds -> wait for them. A WebSocket lasts
      HOURS -> can't wait. Every deploy WILL cut connections; the goal is
      to cut them gracefully.
    - Rolling deploy, step by step:
        1. Orchestrator (Kubernetes / ECS) sends SIGTERM to the old server
        2. Server fails its readiness check -> LB stops sending NEW connections
        3. Wait a few seconds -> the LB has noticed (deregistration delay)
        4. Close existing sockets with 1012 "service restart", spread over
           time, not all at once
        5. Clients reconnect (backoff + jitter) -> LB sends them to a
           healthy server
        6. They reconnect with last_id -> replay fills the gap, nothing lost
        7. Old server exits within the grace period
           (e.g. terminationGracePeriodSeconds)
    - What our code already has:
        client reconnects by itself    6b scheduleReconnect (not after 1008)
        no thundering herd             jitter * (0.5 + random/2)
        no lost messages               Redis stream + last_id replay
        no state lost with the server  sockets local, messages/history in Redis
    - What's missing, about 4 lines in lifespan after yield:
        for ws in list(manager.active_connections):
            await ws.close(code=1012, reason="server restarting")
            await asyncio.sleep(0.01)      # spread the closes out
      plus uvicorn --timeout-graceful-shutdown 30.
    - Close codes:
        1000 normal              1001 going away (tab closed / server down)
        1012 service restart     1006 abnormal, no close frame
        1008 policy violation -> don't retry
    - Catch: after a rolling deploy, NEW servers are empty and OLD ones
      full; long-lived connections don't rebalance by themselves. Fix: now
      and then ask a random share of clients on busy servers to reconnect.

    Part 2: Capacity = how many connections one server holds
    - Cost of one open connection:
        memory   socket buffers + handler coroutine, ~tens of KB
                 (+ our buffer / last_seen entries)
        an fd    Linux default ulimit -n is often 1024 -> the first wall;
                 raise it (e.g. 100k)
        CPU      mostly broadcast: M messages/s to N users = M x N sends.
                 That limits a busy chat, not idle connections.
    - The event loop is single-threaded: 1 process ~ 1 core. 8 cores ->
      8 workers (uvicorn --workers 8 / gunicorn + uvicorn workers). Each
      worker has its OWN ConnectionManager -> even on ONE machine you need
      Redis fan-out between workers. Same reason as two servers.
    - Rough numbers (always load test, e.g. k6 / locust): a Python asyncio
      process holds thousands to tens of thousands of mostly idle
      connections; busy rooms with heavy broadcast far fewer.
    - Slow clients (backpressure): a phone on 2G can't keep up -> unsent
      messages pile up in memory. Fix: bounded queue per connection; full
      -> drop that client (it reconnects + replays). One slow client must
      never eat the server's memory.
    - Load balancer:
        least-connections, not round-robin (connections are long-lived)
        sticky sessions: a WebSocket is one TCP connection -> already
          stuck to one server; only needed for fallbacks like Socket.IO
          long-polling (several HTTP requests must hit the same server)
        LB idle timeout (often 60 s) > heartbeat interval (ties to 6a)

    "How would you scale this to 1 million users?"
        1. Stateless WebSocket servers behind an LB, ~20-50k connections
           each -> dozens of servers, scale horizontally
        2. Shared state outside the servers: Redis stream / Kafka for
           messages, presence + history in Redis / a DB
        3. Per-room channels: a server only gets messages for rooms its
           users are in (not one global "chat" like ours)
        4. Heartbeats clean up dead connections; reconnect with jitter +
           replay handles deploys and failures
        5. Graceful draining with 1012
        6. Monitoring: open connections per server, messages/s, send
           latency, consumer lag, reconnect rate (a reconnect spike =
           something broke)

## Helpful resources

    - FastAPI WebSockets:
        https://fastapi.tiangolo.com/advanced/websockets/
    - MDN, WebSocket API (browser side):
        https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API
    - FastAPI lifespan events:
        https://fastapi.tiangolo.com/advanced/events/
    - Redis Streams:
        https://redis.io/docs/latest/develop/data-types/streams/
    - Redis Pub/Sub:
        https://redis.io/docs/latest/develop/interact/pubsub/
    - redis-py asyncio:
        https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html
    - FastAPI, testing WebSockets:
        https://fastapi.tiangolo.com/advanced/testing-websockets/
