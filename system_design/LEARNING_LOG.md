## System design: real-time notifications for a banking app

    - Mock interview, 2026-12-17. Folder system_design/, branch
      system-design (from main). Notes only, no code. The parts we built
      are in websocket_chat/ (WebSockets, Redis Pub/Sub, heartbeat,
      reconnect + replay) and caching_demo/ (cache-aside, invalidation,
      stampede lock, Redis down).

## The problem

    "Design a real-time notification system for a banking app. When
    something happens on a customer's account (money received, a card
    payment, a login from a new device), the customer sees it in the app
    immediately if the app is open, and gets a push notification on their
    phone if the app is closed."

## Clarifying questions (ask BEFORE designing)

    - My questions: how many users and notifications per day? how fast
      should notifications arrive, and can they be lost?
    - Interviewer's answers:
        10M customers, 2M daily active, 300k app open at the same time
        50M notifications a day; salary day (1st, 9-10am) ~10x for an hour
        in-app within 2 s (99%); push within ~10 s (APNs/FCM out of our hands)
        NEVER lose one (banking); 90-day history
        rare duplicate OK, losing is not
        order matters per ACCOUNT, not across customers
        events come from many internal systems (payments, cards, security)
    - Other good questions to ask: how fast is "immediately"? lost / twice?
      does order matter? history needed? where do events come from?

## Structure of the answer (45-60 min round)

        Clarifying questions                              ~5 min
        Estimates (per second, connections, storage)      ~5 min
        High-level design (boxes + flow)                  ~10-15 min
        Deep dive (the hard parts the interviewer picks)  ~15-20 min
        Failures + monitoring                             ~5 min
    - Main thing: explain the FLOW and WHY each box is there, how each
      requirement is met, what breaks. Bring numbers when they prove a
      requirement is met.

## 1. Requirements, said back

    "10M customers, 2M daily active, 300k online at peak. 50M
    notifications a day, 10x on salary day. In-app within 2 s, push within
    10 s. Never lose one, a rare duplicate is OK. Order per account. 90-day
    history. Events from many internal systems."

## 2. Estimates

        50M / 86,400 s               ~600 per second average
        salary day x10               ~6,000 per second peak
        300k WebSocket connections   ~25k per server -> 12; plan ~20
                                     (spare + deploys)
        storage                      50M/day x 90 days = 4.5 billion rows,
                                     ~500 bytes -> ~2-3 TB

## 3. High-level design

     Payments / Cards / Security systems
                │  publish event (event_id, account_id, type, amount)
                ▼
     ┌──────────────────────────┐
     │ Kafka  "account-events"  │  partition key = account_id -> order per account
     └────────────┬─────────────┘
                  ▼
     ┌──────────────────────────┐  1. dedupe by event_id (seen before? skip)
     │ Notification service     │  2. build the message ("₹5,000 received from ...")
     │ (many consumers)         │  3. SAVE to the notifications DB  <- never lost from here
     └────────────┬─────────────┘  4. is the user online? (Redis presence)
          online  │          │ offline
                  ▼          ▼
     ┌──────────────────┐  ┌────────────────────┐
     │ Redis Pub/Sub /  │  │ Push queue -> push │──► APNs (iPhone) / FCM (Android)
     │ Streams, channel │  │ workers (retries)  │
     │ per gateway      │  └────────────────────┘
     └────────┬─────────┘
              ▼
     ┌──────────────────────────┐  holds the WebSocket connections
     │ WebSocket gateways       │  (= the websocket_chat project)
     │ ~20 servers, behind LB   │
     └────────────┬─────────────┘
                  ▼
          Customer's app  ──► sends ACK (notification_id) back

## 4. One event, step by step: "₹5,000 received"

    1. Payments commits the transaction and, in the SAME DB transaction,
       writes the event to an outbox table (outbox pattern); a small
       process publishes it to Kafka. It can't get lost in between.
    2. Kafka puts it in the partition for that account_id: same account ->
       same partition -> kept in order.
    3. The notification service reads it; event_id seen before -> skip
       (idempotency: retries don't create duplicates).
    4. It SAVES the notification in the notifications DB (status pending).
       From here it can't be lost. Only after the save does it commit the
       Kafka offset.
    5. Presence in Redis: user:42 -> gateway-7.
         online   -> publish to gateway-7's channel -> down the user's
                     WebSocket -> app shows it, sends ACK -> delivered
         offline / no ACK within a few seconds -> push queue -> push
                     worker -> APNs/FCM, retry with backoff
    6. The user opens the app later -> reconnects with last_id -> the
       server replays everything newer from the DB (= websocket Step 6b).
       The 90-day history comes from the same DB.

## 5. How each requirement is met

        Never lose            outbox at the source; Kafka (replicated, on
                              disk); save to DB BEFORE acknowledging;
                              replay on reconnect
        Rare duplicates       at-least-once + dedupe by event_id + app
                              ignores IDs it already has
        Order per account     Kafka partition key = account_id; app sorts
                              by sequence
        In-app < 2 s          presence lookup + push down the open WebSocket
        Salary-day 10x        Kafka absorbs the spike like a buffer;
                              autoscale consumers on consumer lag
        Security alerts first separate high-priority topic for "login from
                              new device", not stuck behind salary messages
        90-day history        DB partitioned by user_id (Cassandra /
                              DynamoDB, or Postgres partitioned by month);
                              TTL deletes old rows
        300k connections      stateless WebSocket gateways behind an LB;
                              heartbeats, reconnect with jitter, draining
                              on deploy (websocket 6a-6c)

    Latency budget, only if asked "how do you meet 2 s?":
        Kafka publish + read      ~50 ms
        notification service      ~50 ms (dedupe + save to DB)
        presence lookup (Redis)   ~1 ms
        gateway -> WebSocket      ~50-200 ms (mobile network)
        total                     well under 2 s

## 6. Failures and monitoring

    - A gateway dies: users reconnect to another (jitter), replay from the
      DB fills the gap.
    - Redis down: presence unknown -> treat users as offline, send push;
      the DB still has everything (caching Step 4 idea).
    - APNs/FCM slow: push queue grows, retry with backoff, nothing lost
      (it's in the DB).
    - A consumer crashes: Kafka gives its partitions to another consumer,
      which continues from the last committed offset.
    - Monitor: Kafka CONSUMER LAG (most important), end-to-end latency
      (event time -> ACK time), push failure rate, WebSocket connection
      count, reconnect rate.

## 7. Follow-ups the interviewer will probably ask

    - Why Kafka and not RabbitMQ? Kafka keeps messages on disk and can
      REPLAY them, very high throughput, per-key ordering through
      partitions. RabbitMQ is great for task queues (used it at my last
      company), but replay + per-account order at this scale is easier
      with Kafka.
    - Why save to the DB before sending? So if anything after fails, the
      notification still exists and is delivered by replay or push.
      SAVE FIRST, THEN DELIVER.
    - How do you avoid sending the same push twice? Dedupe by event_id
      before processing; the push worker records "sent" per notification
      ID and checks it on retry.
    - One user with thousands of events (hot partition)? Rate-limit per
      user and batch: "15 card payments today" instead of 15 pushes.

## 8. How to SAY it in the interview (~2-3 min)

    "Let me follow the ₹5,000 from start to end.

    1. The payments system. When the payment completes, the payments
    service saves the transaction in its database. In the same database
    transaction, it also writes an event to an outbox table. Then a small
    process publishes that event to Kafka. I do it this way so the event
    can't be lost: if the payment is saved, the event is saved too.

    2. Kafka. The event goes to a topic like account-events, and I use the
    account ID as the partition key. That means all events for one account
    go to the same partition, so they stay in order. Kafka also stores
    events on disk, so on salary day, when traffic is ten times higher,
    Kafka just buffers the spike and nothing is dropped.

    3. The notification service. This service reads from Kafka and does
    three things:
      - First, it checks the event ID. If it has already processed this
        event, it skips it. That stops duplicates when something retries.
      - Second, it builds the message, like '₹5,000 received from Rahul'.
      - Third, it saves the notification in the database before sending
        anything. From this point, the notification can't be lost. Only
        after saving does it tell Kafka 'done'.

    4. If the user is online. I keep presence in Redis: which WebSocket
    server each user is connected to. So the service looks up 'user 42 is
    on gateway 7' and sends the notification to gateway 7, using Redis
    Pub/Sub. Gateway 7 pushes it down the user's WebSocket, and the app
    shows it within a second or two. The app sends back an acknowledgement,
    and I mark the notification as delivered.

    5. If the user is offline, or no acknowledgement comes back in a few
    seconds, the service puts it on a push queue. Push workers send it to
    Apple or Google (APNs or FCM), and they retry with backoff if that
    fails.

    6. When the user opens the app later, the app reconnects and sends the
    ID of the last notification it saw. The server replays everything
    newer from the database. So even if a push was missed, the customer
    still sees every notification. The same database also gives them the
    90-day history.

    To summarise: Kafka for order and spikes, save before send so nothing
    is lost, dedupe by event ID for duplicates, WebSockets for fast in-app
    delivery, push for offline users, and replay on reconnect to fill any
    gaps.

    And I'd monitor Kafka consumer lag, end-to-end latency, and push
    failures, so I know quickly if something is going wrong."

    - Tip: say "I built a small version of the WebSocket and replay part
      to understand it" (websocket_chat: WebSockets, Redis Pub/Sub,
      heartbeats, replay with last_id).
