"""Search index, global search and similar-name hints."""

import hashlib
import math
import re
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.normalize import name_key, normalize_text
from app.db.session import SessionLocal
from app.modules.ai import client as ai
from app.modules.search import indexer
from app.modules.search.models import SearchDocument
from tests.conftest import Org, login_as


def index() -> None:
    with SessionLocal() as db:
        while indexer.tick(db):
            pass
        indexer.sweep(db)


class FakeEmbedder:
    """Bag-of-words vectors: texts sharing words point the same way. ``aliases`` makes
    chosen phrases mean the same, as a real model does across scripts or synonyms."""

    def __init__(self) -> None:
        self.aliases: dict[str, str] = {}
        self.calls = 0
        self.fail = False

    def vector(self, text: str) -> list[float]:
        text = normalize_text(text)
        for alias, meaning in self.aliases.items():
            text = text.replace(normalize_text(alias), meaning)
        v = [0.0] * ai.EMBED_DIMS
        for word in re.findall(r"\w+", text):
            v[int(hashlib.sha256(word.encode()).hexdigest(), 16) % ai.EMBED_DIMS] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.fail:
            raise ai.AiError("down")
        return [self.vector(t) for t in texts]


@pytest.fixture
def embedder() -> Iterator[FakeEmbedder]:
    fake = FakeEmbedder()
    settings = get_settings()
    previous_url, previous = settings.embed_url, ai.get_embed()
    settings.embed_url = "http://embed.invalid"
    ai.set_embed(fake)
    yield fake
    settings.embed_url = previous_url
    ai.set_embed(previous)


def customer(client: TestClient, name: str, mobile: str, **fields: Any) -> dict[str, Any]:
    r = client.post(
        "/customers", json={"full_name": name, "mobile": mobile, "allow_duplicate": True, **fields}
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


def found(client: TestClient, q: str) -> list[tuple[str, str, str]]:
    r = client.get("/search", params={"q": q})
    assert r.status_code == 200, r.text
    return [(x["kind"], x["title"], x["match"]) for x in r.json()["results"]]


# -- normalization ------------------------------------------------------------------------


def test_name_key_folds_letters_titles_and_legal_forms() -> None:
    assert name_key("علي رضائی") == name_key("علی رضایی") == "علی رضایی"
    assert name_key("شرکت راهبرد‌نوین") == "راهبردنوین"
    assert name_key("آقای دکتر سعید ملکی") == "سعید ملکی"
    assert name_key("Rahbord Novin Co.") == "rahbord novin"
    assert name_key("شرکت") == "شرکت"  # never empty


# -- index --------------------------------------------------------------------------------


def test_index_follows_records_and_their_owners(org: Org) -> None:
    rep = login_as(org.rep1.id)
    organization = rep.post("/organizations", json={"name": "شرکت راهبرد نوین"}).json()
    c = customer(rep, "سعید ملکی", "09121112233", organization_id=organization["id"])
    lead = rep.post("/leads", json={"full_name": "نیما شجاعی", "mobile": "09123334455"}).json()
    deal = rep.post(
        "/deals", json={"title": "پیاده‌سازی CRM", "customer_id": c["id"], "amount": 1000}
    ).json()
    rep.post("/notes", json={"body": "مشتری از قیمت گله داشت", "deal_id": deal["id"]})
    index()

    with SessionLocal() as db:
        docs = {d.kind: d for d in db.scalars(select(SearchDocument))}
    assert set(docs) == {"customer", "lead", "organization", "deal", "note"}
    assert docs["customer"].subtitle == "شرکت راهبرد نوین"
    assert docs["customer"].owner_ids == [org.rep1.id]
    assert docs["organization"].owner_ids == []
    assert docs["note"].link == f"/deals/{deal['id']}" and docs["note"].title == "پیاده‌سازی CRM"
    assert docs["lead"].link == f"/leads/{lead['id']}"

    # Renaming the organization re-indexes its members; archiving removes the record.
    rep.patch(f"/organizations/{organization['id']}", json={"name": "گروه راهبرد نوین"})
    login_as(org.manager.id).post(f"/leads/{lead['id']}/archive")
    index()
    with SessionLocal() as db:
        docs = {d.kind: d for d in db.scalars(select(SearchDocument))}
    assert docs["customer"].subtitle == "گروه راهبرد نوین"
    assert "lead" not in docs


# -- search -------------------------------------------------------------------------------


def test_search_by_name_text_and_exact_contact_within_scope(org: Org) -> None:
    rep1, rep2 = login_as(org.rep1.id), login_as(org.rep2.id)
    c = customer(rep1, "علی رضایی", "09121112233")
    rep1.post("/notes", json={"body": "پیگیری قرارداد پشتیبانی سالانه", "customer_id": c["id"]})
    customer(rep2, "مریم مرادی", "09125556677")
    index()

    # Spelling variants of the name.
    assert ("customer", "علی رضایی", "name") in found(rep1, "علي رضائی")
    assert ("customer", "علی رضایی", "name") in found(rep1, "رضایی")
    # Words inside a note, opening the record it belongs to.
    assert ("note", "علی رضایی", "text") in found(rep1, "قرارداد پشتیبانی")
    # Exact mobile in any format; never a partial number.
    assert found(rep1, "۰۹۱۲ ۱۱۱ ۲۲۳۳")[0][:2] == ("customer", "علی رضایی")
    assert found(rep1, "0912111") == []

    # Other reps' records are not found; their manager and the admin find both.
    assert found(rep2, "رضایی") == []
    assert ("customer", "علی رضایی", "name") in found(login_as(org.manager.id), "رضایی")
    assert ("customer", "مریم مرادی", "name") in found(login_as(org.admin.id), "مرادی")
    assert found(login_as(org.other_manager.id), "رضایی") == []

    r = rep1.get("/search", params={"q": "رضایی"}).json()
    assert r["semantic"] is False


def test_tickets_are_found_by_their_assignee_and_the_customer_owner(org: Org) -> None:
    rep1 = login_as(org.rep1.id)
    c = customer(rep1, "الهام منصوری", "09121112233")
    t = rep1.post(
        "/tickets", json={"customer_id": c["id"], "subject": "خطای فاکتور", "body": "مبلغ غلط"}
    ).json()
    index()
    assert ("ticket", "خطای فاکتور", "name") in found(rep1, "فاکتور")
    assert found(login_as(org.rep2.id), "فاکتور") == []

    login_as(org.manager.id).post(f"/tickets/{t['id']}/assign", json={"user_id": str(org.rep2.id)})
    index()
    assert ("ticket", "خطای فاکتور", "name") in found(login_as(org.rep2.id), "فاکتور")


def test_finance_staff_have_no_search(org: Org) -> None:
    from app.modules.identity.models import Team, TeamKind, User

    with SessionLocal() as db:
        team = Team(name="مالی", kind=TeamKind.FINANCE)
        user = User(full_name="حسابدار", mobile="+989100000099", role="sales_rep", team=team)
        db.add_all([team, user])
        db.commit()
        finance_id = user.id
    assert login_as(finance_id).get("/search", params={"q": "علی"}).status_code == 403


def test_meaning_search_with_embeddings(org: Org, embedder: FakeEmbedder) -> None:
    rep = login_as(org.rep1.id)
    c = customer(rep, "سعید ملکی", "09121112233")
    rep.post("/notes", json={"body": "قیمت پیشنهادی بالاست", "customer_id": c["id"]})
    index()
    with SessionLocal() as db:
        assert all(d.embedding is not None for d in db.scalars(select(SearchDocument)))

    # No shared words with the note: only the meaning connects them.
    embedder.aliases = {"گله از هزینه": "قیمت بالاست"}
    r = rep.get("/search", params={"q": "گله از هزینه"}).json()
    assert r["semantic"] is True
    hit = next(x for x in r["results"] if x["kind"] == "note")
    assert hit["match"] == "meaning" and "قیمت" in hit["snippet"]

    # Meaning never leaks another rep's records.
    assert [
        x
        for x in login_as(org.rep2.id)
        .get("/search", params={"q": "گله از هزینه"})
        .json()["results"]
    ] == []


def test_embeddings_are_redone_only_when_text_changes(org: Org, embedder: FakeEmbedder) -> None:
    rep = login_as(org.rep1.id)
    c = customer(rep, "سعید ملکی", "09121112233")
    index()
    calls = embedder.calls
    rep.patch(f"/customers/{c['id']}", json={"sms_consent": True})  # stamp moves, text same
    index()
    assert embedder.calls == calls
    rep.patch(f"/customers/{c['id']}", json={"description": "مشتری عمده"})
    index()
    assert embedder.calls > calls


def test_search_works_when_the_embedding_model_is_down(org: Org, embedder: FakeEmbedder) -> None:
    rep = login_as(org.rep1.id)
    customer(rep, "سعید ملکی", "09121112233")
    embedder.fail = True
    index()
    with SessionLocal() as db:
        assert db.scalars(select(SearchDocument.embedding)).one() is None
    r = rep.get("/search", params={"q": "ملکی"}).json()
    assert r["semantic"] is False and r["results"][0]["title"] == "سعید ملکی"

    embedder.fail = False
    index()
    with SessionLocal() as db:
        assert db.scalars(select(SearchDocument.embedding)).one() is not None


# -- similar names ------------------------------------------------------------------------


def similar(client: TestClient, kind: str, name: str) -> list[dict[str, Any]]:
    r = client.get("/search/similar", params={"kind": kind, "name": name})
    assert r.status_code == 200, r.text
    return list(r.json())


def test_similar_people_within_scope_and_near_identical_outside(org: Org) -> None:
    rep1, rep2 = login_as(org.rep1.id), login_as(org.rep2.id)
    c = customer(rep1, "علی رضایی", "09121112233")
    index()

    mine = similar(rep1, "person", "علي رضائی")
    assert mine[0]["id"] == c["id"] and mine[0]["access"] == "full"
    assert mine[0]["link"] == f"/customers/{c['id']}"
    assert similar(rep1, "person", "علی رضا")  # close spelling, own record

    # Another rep: only a near-identical name, and only name and owner.
    other = similar(rep2, "person", "آقای علی رضائی")
    assert other[0]["access"] == "limited" and other[0]["link"] is None
    assert other[0]["owner"]["id"] == str(org.rep1.id) and other[0]["subtitle"] is None
    assert similar(rep2, "person", "علی رضا") == []

    # Editing the record itself does not report it.
    r = rep1.get(
        "/search/similar", params={"kind": "person", "name": "علی رضایی", "exclude_id": c["id"]}
    )
    assert r.json() == []
    assert similar(rep1, "person", "عل") == []


def test_similar_organizations_ignore_legal_forms(org: Org) -> None:
    rep = login_as(org.rep1.id)
    rep.post("/organizations", json={"name": "شرکت راهبرد نوین"})
    rep.post("/organizations", json={"name": "شرکت آبان"})
    index()
    names = [x["full_name"] for x in similar(login_as(org.rep2.id), "organization", "راهبردنوین")]
    assert names == ["شرکت راهبرد نوین"]
    assert [x["full_name"] for x in similar(rep, "organization", "شرکت آرین")] == []


def test_ollama_embed_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "embed_url", "http://ollama:11434")
    sent: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        sent.update(url=url, **kwargs)
        n = len(kwargs["json"]["input"])
        return httpx.Response(
            200,
            json={"embeddings": [[0.1] * ai.EMBED_DIMS] * n},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    assert len(ai.ollama_embed(["a", "b"])) == 2
    assert sent["url"] == "http://ollama:11434/api/embed"

    def wrong_size(url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(
            200, json={"embeddings": [[0.1] * 768]}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx, "post", wrong_size)
    with pytest.raises(ai.AiError):
        ai.ollama_embed(["a"])
