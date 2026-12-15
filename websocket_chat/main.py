from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

app = FastAPI()

# A tiny browser client so we can test without any extra tools.
html = """
<!DOCTYPE html>
<html>
<body>
  <h2>WebSocket Chat</h2>
  <p>You are: <b id="me"></b></p>
  <input id="msg" autocomplete="off"/>
  <button onclick="sendMsg()">Send</button>
  <ul id="messages"></ul>
  <script>
    // Each tab gets a random id, so we can tell the tabs apart
    const clientId = Math.floor(Math.random() * 1000);
    document.getElementById("me").textContent = "user-" + clientId;

    // 1. Open ONE persistent connection; the id goes in the URL path
    const ws = new WebSocket(`ws://localhost:8000/ws/${clientId}`);

    // 2. Server can push to us any time -> this fires
    ws.onmessage = (event) => {
      const li = document.createElement("li");
      li.textContent = event.data;
      document.getElementById("messages").appendChild(li);
    };

    // 3. Client sends over the same open connection (no new HTTP request)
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
        for connection in self.active_connections:  # to every open tab
            await connection.send_text(message)


manager = ConnectionManager()  # One shared instance for the whole app


@app.get("/")
async def get():
    return HTMLResponse(html)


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
