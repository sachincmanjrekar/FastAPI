import asyncio
import contextlib
import os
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
  </div>
  <p id="status"></p>
  <input id="msg" autocomplete="off"/>
  <button onclick="sendMsg()">Send</button>
  <ul id="messages"></ul>
  <script>
    let ws = null;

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
      };
      ws.onclose = (event) => {
        document.getElementById("status").textContent = "Closed, code " + event.code;
      };
      ws.onmessage = (event) => {
        const li = document.createElement("li");
        li.textContent = event.data;
        document.getElementById("messages").appendChild(li);
      };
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

    async def connect(self, websocket: WebSocket):
        await websocket.accept()                   # complete the handshake
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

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


@asynccontextmanager
async def lifespan(_app: FastAPI):  # FastAPI passes the app; not needed here
    task = asyncio.create_task(redis_listener())  # start: subscribe to Redis
    yield                                          # the app runs here
    task.cancel()                                  # stop: end the listener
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
            await manager.send_personal_message(f"You wrote: {data}", websocket)
            await publish(f"{username} says: {data} (via server {SERVER_NAME})")
    except WebSocketDisconnect:                    # tab closed / refreshed
        manager.disconnect(websocket)              # remove it BEFORE publishing
        await publish(f"{username} left the chat (server {SERVER_NAME})")
