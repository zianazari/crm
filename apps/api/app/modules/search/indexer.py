"""Keeps ``search_documents`` in step with the records it describes (run by the worker).

Each kind defines the live rows and a *stamp*: the latest change time of the record and
of whatever its document text or access depends on (a customer's organizations, a
deal's customer, a note's parent). A document is rebuilt when its stamp moves; its
embeddings are cleared only when the text actually changed. Documents whose record is
gone, archived or converted are removed by a periodic sweep.
"""

import hashlib
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.normalize import name_key
from app.modules.activities.models import Note
from app.modules.ai.client import AiError, embeddings_enabled, get_embed
from app.modules.crm.models import Customer, CustomerOrganization, Lead, LeadStatus, Organization
from app.modules.sales.models import Deal
from app.modules.search.models import SearchDocument
from app.modules.tickets.models import Ticket, TicketMessage

logger = logging.getLogger("crm.search")

BATCH = 200
EMBED_BATCH = 16
MAX_BODY = 6000


# The live rows of a kind: (record id, stamp).
type LiveQuery = Select[uuid.UUID, datetime]


@dataclass(frozen=True)
class Doc:
    ref_id: uuid.UUID
    title: str
    subtitle: str | None
    body: str
    owner_ids: list[uuid.UUID]
    link: str
    # Name used for similar-name matching; None for kinds that have no name of their own.
    name: str | None = None


@dataclass(frozen=True)
class Kind:
    name: str
    live: Callable[[], LiveQuery]
    build: Callable[[Session, list[uuid.UUID]], list[Doc]]


def _lines(*parts: tuple[str, str | None]) -> str:
    return "\n".join(
        f"{label}: {value.strip()}" for label, value in parts if value and value.strip()
    )


# -- customers ----------------------------------------------------------------------------


def _customer_live() -> LiveQuery:
    orgs = (
        select(func.max(func.greatest(CustomerOrganization.updated_at, Organization.updated_at)))
        .join(Organization, Organization.id == CustomerOrganization.organization_id)
        .where(CustomerOrganization.customer_id == Customer.id)
        .scalar_subquery()
    )
    return select(Customer.id, func.greatest(Customer.updated_at, orgs)).where(
        Customer.archived_at.is_(None)
    )


def _customer_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    docs = []
    for c in db.scalars(select(Customer).where(Customer.id.in_(ids))).unique():
        orgs = "، ".join(m.organization.name for m in c.organizations)
        docs.append(
            Doc(
                ref_id=c.id,
                title=c.full_name,
                subtitle=orgs or None,
                body=_lines(("مشتری", c.full_name), ("سازمان", orgs), ("توضیحات", c.description)),
                owner_ids=[c.owner_id],
                link=f"/customers/{c.id}",
                name=c.full_name,
            )
        )
    return docs


# -- leads --------------------------------------------------------------------------------


def _lead_live() -> LiveQuery:
    return select(Lead.id, Lead.updated_at).where(
        Lead.archived_at.is_(None), Lead.status != LeadStatus.CONVERTED
    )


def _lead_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    return [
        Doc(
            ref_id=lead.id,
            title=lead.full_name,
            subtitle=lead.company_name,
            body=_lines(
                ("مشتری احتمالی", lead.full_name),
                ("شرکت", lead.company_name),
                ("توضیحات", lead.description),
            ),
            owner_ids=[lead.owner_id],
            link=f"/leads/{lead.id}",
            name=lead.full_name,
        )
        for lead in db.scalars(select(Lead).where(Lead.id.in_(ids)))
    ]


# -- organizations ------------------------------------------------------------------------


def _organization_live() -> LiveQuery:
    return select(Organization.id, Organization.updated_at).where(
        Organization.archived_at.is_(None)
    )


def _organization_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    return [
        Doc(
            ref_id=o.id,
            title=o.name,
            subtitle=o.website,
            body=_lines(("سازمان", o.name), ("وب‌سایت", o.website)),
            owner_ids=[],  # shared reference data, visible to all sales staff
            link=f"/customers?organization={o.id}",
            name=o.name,
        )
        for o in db.scalars(select(Organization).where(Organization.id.in_(ids)))
    ]


# -- deals --------------------------------------------------------------------------------


def _deal_live() -> LiveQuery:
    return (
        select(Deal.id, func.greatest(Deal.updated_at, Customer.updated_at))
        .join(Customer, Customer.id == Deal.customer_id)
        .where(Deal.archived_at.is_(None))
    )


def _deal_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    return [
        Doc(
            ref_id=d.id,
            title=d.title,
            subtitle=d.customer.full_name,
            body=_lines(
                ("فروش", d.title),
                ("مشتری", d.customer.full_name),
                ("سازمان", d.organization.name if d.organization else None),
                ("توضیحات", d.description),
                ("دلیل نتیجه نرسیدن", d.lost_reason),
            ),
            owner_ids=[d.owner_id],
            link=f"/deals/{d.id}",
        )
        for d in db.scalars(select(Deal).where(Deal.id.in_(ids))).unique()
    ]


# -- tickets ------------------------------------------------------------------------------


def _ticket_live() -> LiveQuery:
    return select(Ticket.id, func.greatest(Ticket.updated_at, Customer.updated_at)).join(
        Customer, Customer.id == Ticket.customer_id
    )


def _ticket_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    bodies: dict[uuid.UUID, list[str]] = {}
    for m in db.scalars(
        select(TicketMessage)
        .where(TicketMessage.ticket_id.in_(ids))
        .order_by(TicketMessage.created_at, TicketMessage.id)
    ):
        bodies.setdefault(m.ticket_id, []).append(m.body.strip())
    docs = []
    for t in db.scalars(select(Ticket).where(Ticket.id.in_(ids))).unique():
        owners = [t.customer.owner_id] + ([t.assignee_id] if t.assignee_id else [])
        docs.append(
            Doc(
                ref_id=t.id,
                title=t.subject,
                subtitle=t.customer.full_name,
                body=_lines(("تیکت", t.subject), ("مشتری", t.customer.full_name))
                + "\n"
                + "\n".join(bodies.get(t.id, [])),
                owner_ids=owners,
                link=f"/tickets/{t.id}",
            )
        )
    return docs


# -- notes --------------------------------------------------------------------------------
# A note belongs to its most specific record (deal, else customer, else lead): that
# record's owner decides who finds it, and the result opens that record.


def _note_live() -> LiveQuery:
    return (
        select(
            Note.id,
            func.greatest(Note.updated_at, Deal.updated_at, Customer.updated_at, Lead.updated_at),
        )
        .outerjoin(Deal, Deal.id == Note.deal_id)
        .outerjoin(Customer, Customer.id == Note.customer_id)
        .outerjoin(Lead, Lead.id == Note.lead_id)
    )


def _note_docs(db: Session, ids: list[uuid.UUID]) -> list[Doc]:
    notes = list(db.scalars(select(Note).where(Note.id.in_(ids))))
    deals = {
        d.id: d
        for d in db.scalars(
            select(Deal).where(Deal.id.in_({n.deal_id for n in notes if n.deal_id}))
        )
    }
    customers = {
        c.id: c
        for c in db.scalars(
            select(Customer).where(Customer.id.in_({n.customer_id for n in notes if n.customer_id}))
        )
    }
    leads = {
        lead.id: lead
        for lead in db.scalars(
            select(Lead).where(Lead.id.in_({n.lead_id for n in notes if n.lead_id}))
        )
    }
    docs = []
    for n in notes:
        if n.deal_id and (deal := deals.get(n.deal_id)):
            title, owner, link = deal.title, deal.owner_id, f"/deals/{deal.id}"
        elif n.customer_id and (customer := customers.get(n.customer_id)):
            title, owner, link = customer.full_name, customer.owner_id, f"/customers/{customer.id}"
        elif n.lead_id and (lead := leads.get(n.lead_id)):
            title, owner, link = lead.full_name, lead.owner_id, f"/leads/{lead.id}"
        else:
            continue
        docs.append(
            Doc(
                ref_id=n.id,
                title=title,
                subtitle=f"یادداشت {n.author.full_name}",
                body=n.body.strip(),
                owner_ids=[owner],
                link=link,
            )
        )
    return docs


KINDS: tuple[Kind, ...] = (
    Kind("customer", _customer_live, _customer_docs),
    Kind("lead", _lead_live, _lead_docs),
    Kind("organization", _organization_live, _organization_docs),
    Kind("deal", _deal_live, _deal_docs),
    Kind("ticket", _ticket_live, _ticket_docs),
    Kind("note", _note_live, _note_docs),
)


# -- sync ---------------------------------------------------------------------------------


def _hash(doc: Doc) -> str:
    text = "\x1f".join([doc.title, doc.subtitle or "", doc.body, doc.name or ""])
    return hashlib.sha256(text.encode()).hexdigest()


def _stale(db: Session, kind: Kind) -> list[tuple[uuid.UUID, datetime]]:
    live = kind.live().subquery()
    id_col, stamp_col = live.c[0], live.c[1]
    query = (
        select(id_col, stamp_col)
        .outerjoin(
            SearchDocument,
            and_(SearchDocument.kind == kind.name, SearchDocument.ref_id == id_col),
        )
        .where(or_(SearchDocument.ref_id.is_(None), SearchDocument.source_updated_at < stamp_col))
        .limit(BATCH)
    )
    return [(row[0], row[1]) for row in db.execute(query)]


def sync_documents(db: Session) -> int:
    """Rebuilds stale documents, at most ``BATCH`` per kind; returns how many."""
    total = 0
    for kind in KINDS:
        stale = _stale(db, kind)
        if not stale:
            continue
        stamps = dict(stale)
        docs = {d.ref_id: d for d in kind.build(db, list(stamps))}
        existing = {
            ref: digest
            for ref, digest in db.execute(
                select(SearchDocument.ref_id, SearchDocument.content_hash).where(
                    SearchDocument.kind == kind.name, SearchDocument.ref_id.in_(list(stamps))
                )
            )
        }
        for ref_id, stamp in stamps.items():
            doc = docs.get(ref_id)
            if doc is None:  # e.g. a note whose parent disappeared
                continue
            _write(db, kind.name, doc, stamp, existing.get(ref_id))
            total += 1
        db.commit()
    return total


def _write(db: Session, kind: str, doc: Doc, stamp: datetime, previous_hash: str | None) -> None:
    digest = _hash(doc)
    values: dict[str, Any] = {
        "title": doc.title[:300],
        "subtitle": doc.subtitle[:300] if doc.subtitle else None,
        "body": doc.body[:MAX_BODY],
        "name_key": name_key(doc.name or doc.title)[:300],
        "owner_ids": doc.owner_ids,
        "link": doc.link,
        "source_updated_at": stamp,
        "content_hash": digest,
    }
    if previous_hash != digest:
        values |= {"embedding": None, "embedded_model": None}
    stmt = insert(SearchDocument).values(kind=kind, ref_id=doc.ref_id, **values)
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[SearchDocument.kind, SearchDocument.ref_id], set_=values
        )
    )


def sweep(db: Session) -> int:
    """Removes documents whose record no longer qualifies; returns how many."""
    removed = 0
    for kind in KINDS:
        live_ids = kind.live().with_only_columns(kind.live().selected_columns[0])
        result = db.execute(
            delete(SearchDocument).where(
                SearchDocument.kind == kind.name, SearchDocument.ref_id.not_in(live_ids)
            )
        )
        removed += result.rowcount or 0  # type: ignore[attr-defined]
    db.commit()
    return removed


def embed_pending(db: Session) -> int:
    """Embeds documents without vectors (or made by another model); returns how many."""
    if not embeddings_enabled():
        return 0
    model = get_settings().embed_model
    rows: Sequence[SearchDocument] = db.scalars(
        select(SearchDocument)
        .where(
            or_(
                SearchDocument.embedding.is_(None),
                SearchDocument.embedded_model.is_distinct_from(model),
            )
        )
        .limit(EMBED_BATCH)
    ).all()
    if not rows:
        return 0
    try:
        vectors = get_embed()([f"{r.title}\n{r.body}" for r in rows])
    except AiError as exc:
        db.rollback()
        logger.warning("Embedding failed: %s", exc)
        return 0
    for row, vector in zip(rows, vectors, strict=True):
        row.embedding, row.embedded_model = vector, model
    db.commit()
    return len(rows)


def tick(db: Session) -> bool:
    """One indexing step; returns whether there may be more work right away."""
    built = sync_documents(db)
    embedded = embed_pending(db)
    return bool(built or embedded)


def access_filter(owner_ids: set[uuid.UUID] | None) -> ColumnElement[bool]:
    """Documents the scope may see in full (see the module docstring of models)."""
    if owner_ids is None:
        return SearchDocument.kind.is_not(None)
    return or_(
        func.cardinality(SearchDocument.owner_ids) == 0,
        SearchDocument.owner_ids.overlap(list(owner_ids)),
    )
