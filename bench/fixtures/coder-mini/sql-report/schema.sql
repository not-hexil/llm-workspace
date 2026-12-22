CREATE TABLE customers  (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE orders     (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                         placed_at TEXT NOT NULL,               -- 'YYYY-MM-DD HH:MM:SS'
                         status TEXT NOT NULL);                 -- 'completed', 'refunded', 'pending'
CREATE TABLE order_items(order_id INTEGER NOT NULL REFERENCES orders(id), qty INTEGER NOT NULL, unit_cents INTEGER NOT NULL);
