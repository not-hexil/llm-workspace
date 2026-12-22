WITH o AS (SELECT o.id, o.customer_id, substr(placed_at,1,7) AS month,
                  COALESCE((SELECT SUM(qty*unit_cents) FROM order_items i WHERE i.order_id=o.id),0) AS cents
           FROM orders o WHERE status='completed' AND placed_at >= '2026-01-01' AND placed_at < '2027-01-01'),
     m AS (SELECT month, customer_id, SUM(cents) AS revenue_cents, COUNT(*) AS order_count FROM o GROUP BY month, customer_id),
     r AS (SELECT *, RANK() OVER (PARTITION BY month ORDER BY revenue_cents DESC) AS rk, SUM(revenue_cents) OVER (PARTITION BY month) AS total FROM m)
SELECT month, name, revenue_cents, order_count, ROUND(100.0*revenue_cents/NULLIF(total,0),1) AS share_pct
FROM r JOIN customers c ON c.id=r.customer_id WHERE rk<=2 ORDER BY month, revenue_cents DESC, name;
