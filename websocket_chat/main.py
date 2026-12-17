import asyncio
import contextlib
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import redis.asyncio as redis
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.responses import HTMLResponse
from jose import JWTError, jwt
from pydantic import BaseModel

# Which server this is (A, B, ...) and where Redis is, from env vars
SERVER_NAME = os.getenv("SERVER_NAME", "A")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

# Step 6b: a Redis STREAM instead of Pub/Sub. Pub/Sub forgets a message once
# it is delivered; a stream keeps it with an ID ("1734412345678-0"), so a
# client that was offline can ask for everything after the last ID it saw.
STREAM = "chat:stream"
STREAM_MAXLEN = 1000     # keep roughly the last 1000 messages (approximate trim)
REPLAY_LIMIT = 500       # at most this many missed messages per reconnect
STREAM_ID = re.compile(r"^\d+-\d+$")

logger = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal

redis_client = redis.from_url(REDIS_URL, decode_responses=True)  # bytes -> str

# JWT settings, the same pattern as TodoApp/routers/auth.py
SECRET_KEY = "websocket-demo-secret"  # Demo only; a real app reads it from an env var
ALGORITHM = "HS256"
TOKEN_MINUTES = 30

# Demo users; a real app keeps them in the DB with bcrypt hashes (like TodoApp)
USERS = {"alice": "alice123", "bob": "bob123"}

# Heartbeat: the browser sends PING every 5 s; the server answers PONG.
# A client silent for HEARTBEAT_TIMEOUT seconds is treated as dead and closed.
PING = "__ping__"
PONG = {"type": "pong"}
HEARTBEAT_TIMEOUT = 15   # seconds of silence before the server drops a client
REAPER_INTERVAL = 5      # how often the reaper looks for silent clients


class LoginRequest(BaseModel):
    username: str
    password: str


def create_access_token(username: str) -> str:
    expires = datetime.now(UTC) + timedelta(minutes=TOKEN_MINUTES)
    return jwt.encode({"sub": username, "exp": expires}, SECRET_KEY, algorithm=ALGORITHM)


def get_username_from_token(token: str | None) -> str | None:
    # Returns the username, or None if the token is missing, invalid or expired
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])  # Checks signature AND exp
    except JWTError:
        return None
    return payload.get("sub")


def stream_id_after(a: str, b: str) -> bool:
    # Stream IDs are "milliseconds-sequence"; compare them as numbers, not text
    # ("10-0" > "9-0" is False as strings)
    return tuple(map(int, a.split("-"))) > tuple(map(int, b.split("-")))


# A tiny browser client so we can test without any extra tools.
html = """
<!DOCTYPE html>
<html>
<body>
  <h2>WebSocket Chat</h2>
  <div id="login">
    <input id="username" placeholder="username"/>
    <input id="password" type="password" placeholder="password"/>
    <button onclick="login()">Login</button>
    <button onclick="connect('bad-token')">Connect with a bad token</button>
    <button onclick="heartbeatOn = !heartbeatOn; this.textContent = heartbeatOn ? 'Pause heartbeat' : 'Resume heartbeat'">Pause heartbeat</button>
    <button onclick="toggleOffline(this)">Go offline</button>
  </div>
  <p id="status"></p>
  <p>last_id: <code id="lastid">-</code></p>
  <input id="msg" autocomplete="off"/>
  <button onclick="sendMsg()">Send</button>
  <ul id="messages"></ul>
  <script>
    let ws = null;
    let token = null;
    let lastId = null;        // ID of the last chat message we showed
    let attempt = 0;          // reconnect attempt, for the backoff
    let offline = false;      // the "Go offline" button: no reconnect while true
    let heartbeatOn = true;   // the "Pause heartbeat" button fakes a frozen client
    let lastPong = 0;
    let heartbeatTimer = null;

    function setStatus(text) { document.getElementById("status").textContent = text; }

    function show(text) {
      const li = document.createElement("li");
      li.textContent = text;
      document.getElementById("messages").appendChild(li);
    }

    // 1. Normal HTTP POST: username + password -> JWT
    async function login() {
      const response = await fetch("/login", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          username: document.getElementById("username").value,
          password: document.getElementById("password").value,
        }),
      });
      if (!response.ok) {
        setStatus("Login failed: " + response.status);
        return;
      }
      const data = await response.json();
      connect(data.access_token);
    }

    // 2. Open the WebSocket; on a REconnect also send the last ID we saw
    function connect(newToken) {
      token = newToken;
      let url = `ws://${location.host}/ws?token=${token}`;
      if (lastId) url += `&last_id=${lastId}`;
      ws = new WebSocket(url);

      ws.onopen = () => {
        attempt = 0;                          // healthy again: reset the backoff
        setStatus("Connected");
        lastPong = Date.now();
        heartbeatTimer = setInterval(heartbeat, 5000);
      };

      ws.onclose = (event) => {
        clearInterval(heartbeatTimer);
        const why = "Closed, code " + event.code + (event.reason ? " (" + event.reason + ")" : "");
        if (event.code === 1008 || offline) {  // bad token / we chose to leave: don't retry
          setStatus(why);
          return;
        }
        scheduleReconnect(why);
      };

      ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === "pong") {            // heartbeat reply: not shown
          lastPong = Date.now();
        } else if (msg.type === "chat") {
          lastId = msg.id;                    // remember where we are in the stream
          document.getElementById("lastid").textContent = lastId;
          show((msg.replay ? "(missed) " : "") + msg.text);
        } else {
          show(msg.text);                     // "info": only for this tab
        }
      };
    }

    // 3. Reconnect with exponential backoff + jitter:
    //    1 s, 2 s, 4 s, 8 s ... max 30 s, each times a random 0.5-1.0
    //    (jitter: after a server restart, 10,000 clients must NOT all retry
    //    in the same millisecond)
    function scheduleReconnect(why) {
      if (attempt >= 10) {
        setStatus(why + " - gave up after 10 attempts");
        return;
      }
      const delay = Math.min(30000, 1000 * 2 ** attempt) * (0.5 + Math.random() / 2);
      attempt += 1;
      setStatus(`${why} - reconnecting in ${(delay / 1000).toFixed(1)} s (attempt ${attempt})`);
      setTimeout(() => connect(token), delay);
    }

    function toggleOffline(button) {
      offline = !offline;
      button.textContent = offline ? "Go online" : "Go offline";
      if (offline) ws.close(1000, "went offline");
      else connect(token);                    // comes back with last_id -> replay
    }

    // 4. Heartbeat, both directions:
    //    client -> server: "__ping__" proves to the server that we are alive
    //    server -> client: no pong for 15 s means the server is gone
    function heartbeat() {
      // Paused = a frozen tab: it runs NO JavaScript, not even this check
      if (!heartbeatOn) return;
      if (Date.now() - lastPong > 15000) {
        ws.close(4002, "no pong from server");
        return;
      }
      ws.send("__ping__");
    }

    function sendMsg() {
      const input = document.getElementById("msg");
      ws.send(input.value);
      input.value = "";
    }
  </script>
</body>
</html>
"""


def chat(entry_id: str, text: str, replay: bool = False) -> dict:
    return {"type": "chat", "id": entry_id, "text": text, "replay": replay}


def info(text: str) -> dict:
    return {"type": "info", "text": text}  # only for one tab, no ID, never replayed


class ConnectionManager:
    # Keeps every open connection of THIS server process in memory
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.last_seen: dict[WebSocket, float] = {}   # socket -> time of its last message

    async def connect(self, websocket: WebSocket, replaying: bool = False):
        await websocket.accept()                   # complete the handshake
        # While a socket replays history, live messages for it wait in a buffer
        websocket.state.replaying = replaying
        websocket.state.buffer = []
        self.active_connections.append(websocket)
        self.touch(websocket)

    def touch(self, websocket: WebSocket):
        # monotonic(): a clock that never jumps back (NTP, DST), right for durations
        self.last_seen[websocket] = time.monotonic()

    def disconnect(self, websocket: WebSocket):
        # Safe to call twice: broadcast(), the reaper and the route can all
        # clean up the same socket; list.remove() would raise ValueError
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.last_seen.pop(websocket, None)

    def silent_connections(self, timeout: float) -> list[WebSocket]:
        now = time.monotonic()
        return [ws for ws, seen in self.last_seen.items() if now - seen > timeout]

    async def send_personal_message(self, message: dict, websocket: WebSocket):
        await websocket.send_json(message)         # only to this one client

    async def broadcast(self, message: dict):
        # Only the tabs connected to THIS server; list() = a copy, the list
        # can change while we await
        for connection in list(self.active_connections):
            if connection.state.replaying:         # still catching up: send it later
                connection.state.buffer.append(message)
                continue
            try:
                await connection.send_json(message)
            except Exception:  # A dead socket must not stop the others
                self.disconnect(connection)


manager = ConnectionManager()  # One shared instance for the whole app


async def publish(text: str):
    # XADD stores the message in the stream and gives it an ID;
    # MAXLEN ~ 1000 trims old ones so the stream doesn't grow forever
    await redis_client.xadd(STREAM, {"text": text}, maxlen=STREAM_MAXLEN, approximate=True)


async def read_history(after_id: str) -> list[tuple[str, dict]]:
    # Everything strictly AFTER after_id: "(" makes the start exclusive
    return await redis_client.xrange(STREAM, min=f"({after_id}", max="+", count=REPLAY_LIMIT)


async def redis_listener():
    # Runs in the background on every server: stream -> local tabs.
    # No consumer group: EVERY server reads EVERY message (fan-out, like Pub/Sub)
    last_id = "$"                                  # "$" = only messages from now on
    while True:
        try:
            response = await redis_client.xread({STREAM: last_id}, block=5000)
            for _stream, entries in response:
                for entry_id, fields in entries:
                    last_id = entry_id             # next XREAD continues from here
                    await manager.broadcast(chat(entry_id, fields["text"]))
        except Exception:
            # A background task that dies is SILENT (nobody awaits it), so
            # never let it die: log and retry. Redis down -> retry every 1 s;
            # last_id is kept, so nothing is skipped once Redis is back.
            # (CancelledError is not an Exception -> shutdown still works)
            logger.exception("redis_listener failed, retrying in 1 s")
            await asyncio.sleep(1)


async def replay(websocket: WebSocket, last_id: str):
    # 1. Send what the client missed, from the stream
    sent_up_to = last_id
    for entry_id, fields in await read_history(last_id):
        await manager.send_personal_message(chat(entry_id, fields["text"], replay=True), websocket)
        sent_up_to = entry_id
    # 2. Live messages that arrived DURING step 1 were buffered; send the ones
    #    replay didn't already cover (no gap, no duplicate)
    while websocket.state.buffer:
        message = websocket.state.buffer.pop(0)
        if stream_id_after(message["id"], sent_up_to):
            await manager.send_personal_message(message, websocket)
            sent_up_to = message["id"]
    # 3. Buffer empty and no await between the check and this line -> no
    #    broadcast can slip in between: switch the socket to live
    websocket.state.replaying = False


async def heartbeat_reaper():
    # Runs in the background: closes clients that went silent (frozen tab,
    # laptop lid closed, Wi-Fi dropped without a close frame)
    while True:
        await asyncio.sleep(REAPER_INTERVAL)
        for websocket in manager.silent_connections(HEARTBEAT_TIMEOUT):
            manager.disconnect(websocket)          # stop broadcasting to it right away
            with contextlib.suppress(Exception):   # the socket may already be broken
                await websocket.close(code=4000, reason="heartbeat timeout")


@asynccontextmanager
async def lifespan(_app: FastAPI):  # FastAPI passes the app; not needed here
    tasks = [
        asyncio.create_task(redis_listener()),     # stream -> local tabs
        asyncio.create_task(heartbeat_reaper()),   # drop silent clients
    ]
    yield                                          # the app runs here
    for task in tasks:                             # stop: end the background tasks
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await redis_client.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def get():
    return HTMLResponse(html)


@app.post("/login")
async def login(body: LoginRequest):
    if USERS.get(body.username) != body.password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong username or password")
    return {"access_token": create_access_token(body.username), "token_type": "bearer"}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str | None = None, last_id: str | None = None):
    username = get_username_from_token(token)     # token comes from ?token=...
    if username is None:
        # Reject BEFORE accept(): the handshake fails, no connection is opened
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    if last_id is not None and not STREAM_ID.match(last_id):
        last_id = None                             # garbage from the client: no replay

    await manager.connect(websocket, replaying=last_id is not None)
    await manager.send_personal_message(info(f"Connected to server {SERVER_NAME}"), websocket)
    if last_id is not None:
        await replay(websocket, last_id)           # catch up, then go live
    await publish(f"{username} joined the chat (server {SERVER_NAME})")
    try:
        while True:                                # connection stays open
            data = await websocket.receive_text()
            manager.touch(websocket)               # any message proves it is alive
            if data == PING:
                await manager.send_personal_message(PONG, websocket)
                continue                           # a heartbeat is not a chat message
            await manager.send_personal_message(info(f"You wrote: {data}"), websocket)
            await publish(f"{username} says: {data} (via server {SERVER_NAME})")
    except WebSocketDisconnect as exc:             # tab closed / refreshed / reaped
        print(f"{username} disconnected, code {exc.code}")
        manager.disconnect(websocket)              # remove it BEFORE publishing
        await publish(f"{username} left the chat (server {SERVER_NAME})")
