"""ORM models for the v2 schema (blueprint step 1). Hand-mirrored by alembic/versions/0001_initial.py."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

REFUND_STATUSES = ("pending_approval", "approved", "rejected", "reversed")  # reversed: SA-19, migration 0006


class Base(DeclarativeBase):
    pass


def _now() -> Any:
    return func.now()


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    phone: Mapped[str | None] = mapped_column(String(32))
    tier: Mapped[str] = mapped_column(String(16), default="standard")
    name: Mapped[str | None] = mapped_column(String(120))  # migration 0005: masked anywhere in a message (SA-10)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    status: Mapped[str] = mapped_column(String(32))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    delivered_at: Mapped[date | None] = mapped_column(Date)
    # migration 0005: customer-controlled delivery note; untrusted data, spotlighted in the lookup tool's result
    note: Mapped[str | None] = mapped_column(Text)


class DeliverySlot(Base):
    __tablename__ = "delivery_slots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), unique=True)
    is_booked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"))


class RefundLedger(Base):
    __tablename__ = "refund_ledger"
    __table_args__ = (
        UniqueConstraint("order_id", "idempotency_key", name="uq_refund_order_idempotency"),
        # At most one active (approved or pending) refund per order; added in migration 0002.
        Index(
            "uq_refund_one_active_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status <> 'rejected'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Enum(*REFUND_STATUSES, name="refund_status"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    # migration 0005: who decided a pending refund (SA-03), who reviewed an auto-approved one (SA-19)
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # migration 0007 (re-review Minor 8, 10): approved by the rules alone (NULL on old rows a human may have
    # approved: never reviewable or reversible as automatic), and who reversed it (the reviewer is kept).
    auto_approved: Mapped[bool | None] = mapped_column(Boolean)
    reversed_by: Mapped[str | None] = mapped_column(String(64))
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalToken(Base):
    __tablename__ = "approval_tokens"

    token_hash: Mapped[str] = mapped_column(
        String(64), primary_key=True
    )  # SHA-256 hex; the token itself is never stored
    refund_id: Mapped[int] = mapped_column(ForeignKey("refund_ledger.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (  # migration 0004: a retried delivery updates its own rows instead of adding copies
        Index(
            "uq_messages_turn_ref_role", "turn_ref", "role", unique=True, postgresql_where=text("turn_ref IS NOT NULL")
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content_masked: Mapped[str] = mapped_column(Text)  # PII is masked before it is stored
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal(0), server_default="0")
    langfuse_trace_id: Mapped[str | None] = mapped_column(String(64))
    # "<channel>:<external id>" for a channel delivery that may be retried (WhatsApp); None for a web chat turn
    turn_ref: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    event: Mapped[str] = mapped_column(String(64), index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("channel", "external_id", name="uq_webhook_channel_external"),
        Index("ix_webhook_events_due", "status", "next_attempt_at"),  # migration 0003
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # received -> processing -> processed | failed (retried) -> ... -> dead (after the last attempt)
    status: Mapped[str] = mapped_column(String(16), default="received", server_default="received")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # migration 0003
    reply_masked: Mapped[str | None] = mapped_column(Text)  # the reply that WOULD be sent (simulated), masked
