import asyncio
import contextlib
import os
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
CHANNEL = "chat"  # Every server publishes to and subscribes to this one channel

redis_client = redis.from_url(REDIS_URL, decode_responses=True)  # bytes -> str

# JWT settings, the same pattern as TodoApp/routers/auth.py
SECRET_KEY = "websocket-demo-secret"  # Demo only; a real app reads it from an env var
ALGORITHM = "HS256"
TOKEN_MINUTES = 30

# Demo users; a real app keeps them in the DB with bcrypt hashes (like TodoApp)
USERS = {"alice": "alice123", "bob": "bob123"}

# Heartbeat: the browser sends PING every 5 s; the server answers PONG.
# A client silent for HEARTBEAT_TIMEOUT seconds is treated as dead and closed.
PING, PONG = "__ping__", "__pong__"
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
  </div>
  <p id="status"></p>
  <input id="msg" autocomplete="off"/>
  <button onclick="sendMsg()">Send</button>
  <ul id="messages"></ul>
  <script>
    let ws = null;
    let heartbeatOn = true;   // the "Pause heartbeat" button fakes a frozen client
    let lastPong = 0;
    let heartbeatTimer = null;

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
        document.getElementById("status").textContent = "Login failed: " + response.status;
        return;
      }
      const data = await response.json();
      connect(data.access_token);
    }

    // 2. Open the WebSocket with the token in the query string
    //    (browsers can't set an Authorization header on a WebSocket)
    function connect(token) {
      ws = new WebSocket(`ws://${location.host}/ws?token=${token}`);
      ws.onopen = () => {
        document.getElementById("status").textContent = "Connected";
        lastPong = Date.now();
        heartbeatTimer = setInterval(heartbeat, 5000);
      };
      ws.onclose = (event) => {
        clearInterval(heartbeatTimer);
        document.getElementById("status").textContent =
          "Closed, code " + event.code + (event.reason ? " (" + event.reason + ")" : "");
      };
      ws.onmessage = (event) => {
        if (event.data === "__pong__") {      // heartbeat reply: not a chat message
          lastPong = Date.now();
          return;
        }
        const li = document.createElement("li");
        li.textContent = event.data;
        document.getElementById("messages").appendChild(li);
      };
    }

    // 3. Heartbeat, both directions:
    //    client -> server: "__ping__" proves to the server that we are alive
    //    server -> client: no "__pong__" for 15 s means the server is gone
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


class ConnectionManager:
    # Keeps every open connection of THIS server process in memory
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.last_seen: dict[WebSocket, float] = {}   # socket -> time of its last message

    async def connect(self, websocket: WebSocket):
        await websocket.accept()                   # complete the handshake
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

    async def send_personal_message(self, message: str, websocket: WebSocket):
        await websocket.send_text(message)         # only to this one client

    async def broadcast(self, message: str):
        # Only the tabs connected to THIS server; list() = a copy, the list
        # can change while we await
        for connection in list(self.active_connections):
            try:
                await connection.send_text(message)
            except Exception:  # A dead socket must not stop the others
                self.disconnect(connection)


manager = ConnectionManager()  # One shared instance for the whole app


async def publish(message: str):
    # Instead of broadcasting directly: send to Redis -> every server gets it
    await redis_client.publish(CHANNEL, message)


async def redis_listener():
    # Runs in the background on every server: Redis -> local tabs
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(CHANNEL)
    async for message in pubsub.listen():
        if message["type"] == "message":         # skip the "subscribe" confirmation
            await manager.broadcast(message["data"])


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
        asyncio.create_task(redis_listener()),     # Redis -> local tabs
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
async def websocket_endpoint(websocket: WebSocket, token: str | None = None):
    username = get_username_from_token(token)     # token comes from ?token=...
    if username is None:
        # Reject BEFORE accept(): the handshake fails, no connection is opened
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await manager.connect(websocket)
    await manager.send_personal_message(f"Connected to server {SERVER_NAME}", websocket)
    await publish(f"{username} joined the chat (server {SERVER_NAME})")
    try:
        while True:                                # connection stays open
            data = await websocket.receive_text()
            manager.touch(websocket)               # any message proves it is alive
            if data == PING:
                await manager.send_personal_message(PONG, websocket)
                continue                           # a heartbeat is not a chat message
            await manager.send_personal_message(f"You wrote: {data}", websocket)
            await publish(f"{username} says: {data} (via server {SERVER_NAME})")
    except WebSocketDisconnect as exc:             # tab closed / refreshed / reaped
        print(f"{username} disconnected, code {exc.code}")
        manager.disconnect(websocket)              # remove it BEFORE publishing
        await publish(f"{username} left the chat (server {SERVER_NAME})")
