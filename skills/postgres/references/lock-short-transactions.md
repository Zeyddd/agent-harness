---
title: Keep Transactions Short to Reduce Lock Contention
impact: MEDIUM-HIGH
impactDescription: 3-5x throughput improvement, fewer deadlocks
tags: transactions, locking, contention, performance
---

## Keep Transactions Short to Reduce Lock Contention

Long-running transactions hold locks that block other queries. Keep transactions as short as possible.

**Incorrect (long transaction with external calls):**

```sql
begin;
select * from orders where id = 1 for update;  -- Lock acquired

-- Application makes HTTP call to payment API (2-5 seconds)
-- Other queries on this row are blocked!

update orders set status = 'paid' where id = 1;
commit;  -- Lock held for entire duration
```

**Correct (claim first, call the API outside the transaction):**

```sql
-- 1. Claim the order in a short transaction; only one worker gets a row back
update orders
set status = 'processing', payment_key = gen_random_uuid()
where id = $1 and status = 'pending'
returning payment_key;

-- 2. Application, no transaction open:
--    paymentAPI.charge(..., idempotency_key = payment_key,
--                      merchant_reference = payment_key)

-- 3. Record the result in another short transaction
update orders
set status = 'paid', payment_id = $2
where id = $1 and status = 'processing';
```

The stable idempotency key lets a retry of the same attempt return the original charge instead of charging twice, but only while the provider retains the key: Stripe API v1 may prune keys once they are at least 24 hours old and treats a reused key after that as a new request. Retry with the key only inside the provider's documented retention window. Also send `payment_key` as a durable provider-side merchant reference (for example order metadata). Reconcile orders left in `processing` (worker crash, timeout), and any uncertain attempt older than the window, by looking up that reference at the provider; do not retry them or reset them to `pending` blindly.

Use `statement_timeout` to prevent runaway transactions:

```sql
-- Session: abort any single statement running longer than 30 seconds
set statement_timeout = '30s';

-- Transaction only: applies until commit or rollback
begin;
set local statement_timeout = '5s';
-- ...
commit;
```

`statement_timeout` bounds each statement, not the whole transaction; use `idle_in_transaction_session_timeout` for sessions left idle inside an open transaction.

Reference: [Transaction Management](https://www.postgresql.org/docs/current/tutorial-transactions.html)
