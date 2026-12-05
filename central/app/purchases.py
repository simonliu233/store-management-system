"""Store cash movements and their atomic member totals."""
from .db import first, run, set_member
from .errors import DomainError
from .events import duplicate, fingerprint


def check_member(db, store, check_id, at, *, purchase, actor=None):
    result = first(db, "SELECT * FROM ft_check(:id, :store, :at, :purchase, :actor)",
                   id=check_id, store=store.id, at=at, purchase=purchase, actor=actor)
    if not result:
        raise DomainError("member_check_invalid", 403)
    return result


def update_totals(db, store, member, currency, count_delta, net_delta):
    if member is None:
        return
    set_member(db, member)
    fields = {"chain": store.chain_id, "member": member, "currency": currency,
              "count": count_delta, "net": net_delta}
    if net_delta > 0:
        run(db, """INSERT INTO member_spend_totals
            (chain_id, member_id, currency, purchase_count, net_minor, updated_at)
            VALUES (:chain, :member, :currency, :count, :net, now())
            ON CONFLICT (chain_id, member_id, currency) DO UPDATE
            SET purchase_count = member_spend_totals.purchase_count + excluded.purchase_count,
                net_minor = member_spend_totals.net_minor + excluded.net_minor, updated_at = now()""", **fields)
        return
    result = run(db, """UPDATE member_spend_totals SET purchase_count = purchase_count + :count,
        net_minor = net_minor + :net, updated_at = now()
        WHERE chain_id = :chain AND member_id = :member AND currency = :currency""", **fields)
    if result.rowcount != 1:
        raise RuntimeError("Refund has no corresponding member total")


def paid(db, store, body, at, *, change_id=None, actor=None):
    content = fingerprint([at.isoformat(), body.model_dump(mode="json")])
    base = {"store": store.id, "order": body.pos_order_no}
    query = "SELECT content_hash FROM orders WHERE store_id = :store AND pos_order_no = :order"
    old = first(db, query, **base)
    if old:
        return duplicate(old["content_hash"], content)
    if body.currency != store.currency:
        raise DomainError("currency_mismatch")
    member = None
    if body.member_check_id:
        member = check_member(db, store, body.member_check_id, at, purchase=True, actor=actor)["member_id"]

    result = run(db, """INSERT INTO orders
        (store_id, pos_order_no, business_date, paid_at, currency, amount_minor,
         chain_id, member_id, member_check_id, change_id, content_hash)
        VALUES (:store, :order, :day, :at, :currency, :amount, :chain, :member, :check_id, :change, :hash)
        ON CONFLICT DO NOTHING""",
        **base, day=store.day(at), at=at, currency=body.currency, amount=body.amount_minor,
        chain=store.chain_id, member=member, check_id=body.member_check_id, change=change_id, hash=content)
    if not result.rowcount:
        old = first(db, query, **base)
        if not old:
            raise DomainError("member_check_already_used", 409)
        return duplicate(old["content_hash"], content)
    update_totals(db, store, member, body.currency, 1, body.amount_minor)
    return "accepted"


def refunded(db, store, body, at, *, change_id=None, employee_day=None):
    content = fingerprint([at.isoformat(), body.model_dump(mode="json")])
    params = {"store": store.id, "number": body.pos_refund_no}
    query = "SELECT content_hash FROM refunds WHERE store_id = :store AND pos_refund_no = :number"
    existing = first(db, query, **params)
    if existing:
        return duplicate(existing["content_hash"], content)

    order = first(db, """SELECT amount_minor, refunded_minor, member_id, currency, paid_at, business_date
        FROM orders WHERE store_id = :store AND pos_order_no = :order FOR UPDATE""",
        store=store.id, order=body.pos_order_no)
    if not order:
        raise DomainError("order_not_available", 409, retry=True)
    # A concurrent refund might have arrived while we acquired the order lock.
    existing = first(db, query, **params)
    if existing:
        return duplicate(existing["content_hash"], content)
    if employee_day is not None and employee_day != order["business_date"]:
        raise DomainError("refund_target_forbidden", 403)
    if order["currency"] != body.currency or body.currency != store.currency:
        raise DomainError("currency_mismatch")
    if at < order["paid_at"]:
        raise DomainError("refund_before_payment")
    new_refund = order["refunded_minor"] + body.amount_minor
    if new_refund > order["amount_minor"]:
        raise DomainError("refund_exceeds_balance", 409)
    result = run(db, """INSERT INTO refunds
        (store_id, pos_refund_no, pos_order_no, business_date, refunded_at, currency, amount_minor, change_id, content_hash)
        VALUES (:store, :number, :order, :day, :at, :currency, :amount, :change, :hash)
        ON CONFLICT DO NOTHING""", **params, order=body.pos_order_no, day=store.day(at), at=at,
        currency=body.currency, amount=body.amount_minor, change=change_id, hash=content)
    if not result.rowcount:
        return duplicate(first(db, query, **params)["content_hash"], content)
    run(db, "UPDATE orders SET refunded_minor = :total WHERE store_id = :store AND pos_order_no = :order",
        total=new_refund, store=store.id, order=body.pos_order_no)
    update_totals(db, store, order["member_id"], body.currency,
                  -int(new_refund == order["amount_minor"]), -body.amount_minor)
    return "accepted"


def returned(db, store, body, at, *, change_id):
    content = fingerprint([at.isoformat(), body.model_dump(mode="json")])
    key = {"store": store.id, "number": body.pos_return_no}
    query = "SELECT content_hash FROM merchandise_returns WHERE store_id = :store AND pos_return_no = :number"
    existing = first(db, query, **key)
    if existing:
        return duplicate(existing["content_hash"], content)
    order = first(db, """SELECT paid_at FROM orders
        WHERE store_id = :store AND pos_order_no = :order""", store=store.id, order=body.pos_order_no)
    if not order:
        raise DomainError("order_not_available", 409)
    if at < order["paid_at"]:
        raise DomainError("return_before_payment")
    result = run(db, """INSERT INTO merchandise_returns
        (store_id, pos_return_no, pos_order_no, business_date, received_at, quantity, content_hash, change_id)
        VALUES (:store, :number, :order, :day, :at, :quantity, :hash, :change)
        ON CONFLICT DO NOTHING""", **key, order=body.pos_order_no, day=store.day(at),
        at=at, quantity=body.quantity, hash=content, change=change_id)
    if not result.rowcount:
        return duplicate(first(db, query, **key)["content_hash"], content)
    return "accepted"
