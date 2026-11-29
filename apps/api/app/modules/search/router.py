"""Global search and similar-name hints (spec 4.1 duplicates; header search).

* ``GET /search``: names (spelling-tolerant trigram match on normalized names), text
  (substring in the indexed content), meaning (embedding similarity, when an embedding
  model is configured) and exact mobile/email. Only records the user may see in full.
* ``GET /search/similar``: while a person or organization is being entered, records
  with a similar name. Near-identical names outside the user's scope are reported in
  limited form (name and owner), like the existing mobile/email duplicate check, so the
  user can talk to the owner instead of creating a second record; looser matches are
  only shown within scope, so the endpoint cannot be used to browse others' customers.
  Matching is by spelling (trigrams of normalized names), not by embeddings: measured
  on bge-m3, name vectors rank different people with a shared first or family name
  («علی رضایی» / «مهدی رضایی», 0.84) above the same name in another script
  («علی رضایی» / «Ali Rezaei», 0.63), so no threshold separates duplicates from
  namesakes.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.normalize import name_key, normalize_email, normalize_mobile, normalize_text
from app.modules.ai.client import AiError, embeddings_enabled, get_embed
from app.modules.auth.deps import DbDep, require_csrf
from app.modules.crm.access import AccessScope
from app.modules.crm.common import ScopeDep, require_sales_access
from app.modules.crm.models import Customer, Lead, LeadStatus
from app.modules.crm.schemas import UserRef
from app.modules.identity.models import User
from app.modules.search.indexer import access_filter
from app.modules.search.models import SearchDocument

logger = logging.getLogger("crm.search")

router = APIRouter(
    prefix="/search",
    tags=["search"],
    dependencies=[Depends(require_csrf), Depends(require_sales_access)],
)

Kind = Literal["customer", "lead", "organization", "deal", "ticket", "note"]
Match = Literal["contact", "name", "text", "meaning"]

# Thresholds checked against Persian names and real bge-m3 vectors (see the PR).
NAME_SIMILARITY = 0.45  # trigram similarity of normalized names, within scope
NAME_SIMILARITY_ANY_SCOPE = 0.8  # near-identical: also reported outside scope (limited)
TEXT_MEANING = 0.60  # bge-m3: right document 0.61-0.75, others and off-topic <= 0.57
SNIPPET = 160


class SearchResult(BaseModel):
    kind: Kind
    id: uuid.UUID
    title: str
    subtitle: str | None
    snippet: str | None
    link: str
    match: Match
    score: float


class SearchOut(BaseModel):
    q: str
    semantic: bool
    results: list[SearchResult]


class SimilarOut(BaseModel):
    kind: Kind
    id: uuid.UUID
    full_name: str
    subtitle: str | None
    owner: UserRef | None
    access: Literal["full", "limited"]
    link: str | None
    score: float


@dataclass
class _Hit:
    doc: SearchDocument
    match: Match
    score: float


def _embed_one(text: str) -> list[float] | None:
    if not embeddings_enabled():
        return None
    try:
        return get_embed()([text])[0]
    except AiError as exc:
        logger.warning("Query embedding failed, searching without meaning: %s", exc)
        return None


def _snippet(body: str, q: str) -> str:
    # Drop the «label: » prefixes of the indexed text; they are for the model.
    text = " ".join(re.sub(r"^[^:\n]{1,30}: ", "", line) for line in body.splitlines())
    at = text.find(q)
    if at < 0:
        return text[:SNIPPET] + ("…" if len(text) > SNIPPET else "")
    start = max(0, at - SNIPPET // 3)
    piece = text[start : start + SNIPPET]
    return ("…" if start else "") + piece + ("…" if start + SNIPPET < len(text) else "")


def _contact_hits(db: Session, scope: AccessScope, q: str) -> list[tuple[str, uuid.UUID]]:
    """Exact normalized mobile or email, as in the list pages: never partial."""
    mobile, email = normalize_mobile(q), normalize_email(q)
    if not mobile and not email:
        return []
    refs: list[tuple[str, uuid.UUID]] = []
    for kind, model in (("customer", Customer), ("lead", Lead)):
        condition = or_(
            *([model.mobile == mobile] if mobile else []),
            *([model.email == email] if email else []),
        )
        query = select(model.id).where(
            condition, model.archived_at.is_(None), scope.full_access_filter(model.owner_id)
        )
        if model is Lead:
            query = query.where(Lead.status != LeadStatus.CONVERTED)
        refs += [(kind, ref) for ref in db.scalars(query.limit(10))]
    return refs


@router.get("")
def search(
    db: DbDep,
    scope: ScopeDep,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> SearchOut:
    q = q.strip()
    visible = access_filter(scope.owner_ids())
    hits: dict[tuple[str, uuid.UUID], _Hit] = {}

    def keep(doc: SearchDocument, match: Match, score: float) -> None:
        key = (doc.kind, doc.ref_id)
        if key not in hits or hits[key].score < score:
            hits[key] = _Hit(doc, match, round(score, 3))

    if contacts := _contact_hits(db, scope, q):
        for doc in db.scalars(
            select(SearchDocument).where(
                or_(
                    *(
                        and_(SearchDocument.kind == kind, SearchDocument.ref_id == ref)
                        for kind, ref in contacts
                    )
                )
            )
        ):
            keep(doc, "contact", 1.0)

    key, text = name_key(q), normalize_text(q)
    if key:
        name_score = func.word_similarity(key, SearchDocument.name_key)
        contains = SearchDocument.name_key.icontains(key, autoescape=True)
        in_body = SearchDocument.body.icontains(q, autoescape=True)
        rows = db.execute(
            select(SearchDocument, name_score, contains, in_body)
            .where(visible, or_(name_score >= 0.5, contains, in_body))
            .order_by(contains.desc(), name_score.desc())
            .limit(limit * 2)
        )
        for doc, score, name_hit, body_hit in rows:
            if name_hit or score >= 0.5:
                keep(doc, "name", 1.0 if name_hit else 0.6 + 0.4 * float(score))
            elif body_hit:
                keep(doc, "text", 0.6)

    vector = _embed_one(q) if len(text) >= 3 else None
    if vector is not None:
        distance = SearchDocument.embedding.cosine_distance(vector)
        for doc, dist in db.execute(
            select(SearchDocument, distance)
            .where(visible, SearchDocument.embedding.is_not(None))
            .order_by(distance)
            .limit(limit)
        ):
            similarity = 1 - float(dist)
            if similarity >= TEXT_MEANING:
                # Below every name match: meaning complements, it does not outrank names.
                keep(doc, "meaning", 0.5 * similarity)

    ranked = sorted(hits.values(), key=lambda h: -h.score)[:limit]
    return SearchOut(
        q=q,
        semantic=vector is not None,
        results=[
            SearchResult(
                kind=h.doc.kind,
                id=h.doc.ref_id,
                title=h.doc.title,
                subtitle=h.doc.subtitle,
                snippet=_snippet(h.doc.body, q) if h.match in ("text", "meaning") else None,
                link=h.doc.link,
                match=h.match,
                score=h.score,
            )
            for h in ranked
        ],
    )


@router.get("/similar")
def similar(
    db: DbDep,
    scope: ScopeDep,
    kind: Literal["person", "organization"],
    name: Annotated[str, Query(min_length=2, max_length=200)],
    exclude_id: uuid.UUID | None = None,
) -> list[SimilarOut]:
    key = name_key(name)
    if len(key.replace(" ", "")) < 3:
        return []
    kinds = ["customer", "lead"] if kind == "person" else ["organization"]
    visible = access_filter(scope.owner_ids())
    base: ColumnElement[bool] = SearchDocument.kind.in_(kinds)
    if exclude_id is not None:
        base = and_(base, SearchDocument.ref_id != exclude_id)

    spelling = func.similarity(SearchDocument.name_key, key)
    candidates: list[tuple[SearchDocument, float]] = []
    for doc, score in db.execute(
        select(SearchDocument, spelling)
        .where(
            base,
            or_(
                and_(visible, spelling >= NAME_SIMILARITY),
                spelling >= NAME_SIMILARITY_ANY_SCOPE,
            ),
        )
        .order_by(spelling.desc())
        .limit(6)
    ):
        candidates.append((doc, float(score)))

    owner_ids = {d.owner_ids[0] for d, _ in candidates if d.owner_ids}
    owners = {u.id: u for u in db.scalars(select(User).where(User.id.in_(owner_ids)))}
    out = []
    for doc, score in candidates:
        owner = owners.get(doc.owner_ids[0]) if doc.owner_ids else None
        full = not doc.owner_ids or any(scope.has_full_access(o) for o in doc.owner_ids)
        out.append(
            SimilarOut(
                kind=doc.kind,
                id=doc.ref_id,
                full_name=doc.title,
                subtitle=doc.subtitle if full else None,
                owner=UserRef.model_validate(owner) if owner else None,
                access="full" if full else "limited",
                link=doc.link if full else None,
                score=round(score, 3),
            )
        )
    return out
