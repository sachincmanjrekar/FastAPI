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

## Helpful resources

    - FastAPI WebSockets:
        https://fastapi.tiangolo.com/advanced/websockets/
    - MDN, WebSocket API (browser side):
        https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API
