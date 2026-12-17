# Aurum Noir

A fictional haute-horlogerie maison, built as a small full-stack project:
a one-file luxury storefront, a dependency-free Python API, a strictly typed
TypeScript client, and a Java tool that turns the waitlist into a report.

```
aurum-noir/
├── web/index.html              storefront: HTML, CSS and JavaScript in one file
├── server/
│   ├── app.py                  Python API + static host (standard library only)
│   └── catalog.json            single source of truth for products and prices
├── client/
│   ├── src/quote.ts            pricing logic and typed API client
│   └── src/quote.test.ts       node:test suite
├── analytics/WaitlistReport.java   waitlist CSV -> summary report
└── data/                       SQLite database and CSV exports land here
```

## Run it

Needs Python 3.10+. Node 20+ and Java 17+ are only for the optional parts.

```bash
python3 server/app.py                    # http://127.0.0.1:8000
```

Open the page, configure a watch, leave an email. Then:

```bash
python3 server/app.py export > data/waitlist.csv
java analytics/WaitlistReport.java data/waitlist.csv

cd client && npm install && npm test     # TypeScript client tests
```

## API

| Method | Path            | Purpose                                                   |
|--------|-----------------|-----------------------------------------------------------|
| GET    | `/api/health`   | liveness check                                            |
| GET    | `/api/catalog`  | collections, finishes, straps                             |
| POST   | `/api/quote`    | `{collection, finish, strap}` -> itemised total           |
| POST   | `/api/waitlist` | `{email, config?}` -> `201 joined` or `200 already`       |

Requests are capped at 8 KB, POSTs are limited to 10 per IP per minute,
duplicate emails are ignored case-insensitively, and static files cannot
escape `web/`.

## Honest limits

- The rate limiter and database are built for a single process. Behind a load
  balancer, move both to shared storage and put TLS in front.
- Prices live in `catalog.json`, and the page still carries its own copy for
  instant previews. Change both together.
- Aurum Noir is invented. Replace the copy, prices and legal text before
  taking real orders.
