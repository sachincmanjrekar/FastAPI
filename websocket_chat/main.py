from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

app = FastAPI()

# A tiny browser client so we can test without any extra tools.
html = """
<!DOCTYPE html>
<html>
<body>
  <h2>WebSocket Echo</h2>
  <input id="msg" autocomplete="off"/>
  <button onclick="sendMsg()">Send</button>
  <ul id="messages"></ul>
  <script>
    // 1. Open ONE persistent connection (HTTP Upgrade handshake happens here)
    const ws = new WebSocket("ws://localhost:8000/ws");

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


@app.get("/")
async def get():
    return HTMLResponse(html)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()                 # complete the handshake
    try:
        while True:                          # connection stays open
            data = await websocket.receive_text()
            await websocket.send_text(f"Echo: {data}")
    except WebSocketDisconnect:              # browser tab closed / refreshed
        print("Client disconnected")
