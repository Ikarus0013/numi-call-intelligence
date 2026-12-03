"""Tests for the Chat HTTP surface (NUM-1369).

Exercised end-to-end against a real DB with the `/chat` router mounted and
`get_principal` / `get_db` overridden to simulate a logged-in member:

- CRUD: create / list / get-history for own conversations.
- SSE framing: `POST .../messages` streams `event: token`* then a single
  `event: done` carrying an honest `grounded:false` refusal (the seeded member
  has no meetings, so the NUM-1366 answer engine refuses without retrieving),
  and both turns are persisted.
- Scope guard: a member never reads another workspace's OR another member's
  conversations/messages (own-conversations-only).
- Unmounted contract: with the router absent (CHAT_ENABLED=false) every
  `/chat/*` path 404s.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.chat import router as chat_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.conversation import ChatConversation, ChatMessage
from app.models.user import User
from app.models.workspace import Workspace
from app.services.chat_retrieval import REFUSAL_MESSAGE


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="Chat Test WS",
        slug=f"chat-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"chat-{uuid.uuid4().hex[:8]}@example.com",
        name="Chat User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


@pytest.fixture()
def seeded():
    """ws_a with two members (a1 owner, a2 same-workspace peer) + ws_b/user_b."""
    db = SessionLocal()
    created = {"workspaces": [], "conversations": []}
    try:
        ws_a = _new_workspace(db)
        ws_b = _new_workspace(db)
        db.flush()
        user_a1 = _new_user(db)
        user_a2 = _new_user(db)
        user_b = _new_user(db)
        db.commit()

        created["workspaces"] = [ws_a.id, ws_b.id]
        yield {
            "ws_a": ws_a.id,
            "ws_b": ws_b.id,
            "user_a1": user_a1.id,
            "user_a2": user_a2.id,
            "user_b": user_b.id,
            "_created": created,
        }
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(ChatMessage).filter(
                    ChatMessage.workspace_id.in_(created["workspaces"])
                ).delete(synchronize_session=False)
                cleanup.query(ChatConversation).filter(
                    ChatConversation.workspace_id.in_(created["workspaces"])
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _make_client(workspace_id, user_id) -> TestClient:
    """App with only the chat router (simulating CHAT_ENABLED=true), get_db
    overridden, and get_principal pinned to the given workspace/user."""
    app = FastAPI()
    app.include_router(chat_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=user_id,
            workspace_id=workspace_id,
            role="member",
            session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    """Parse an SSE body into a list of (event, data-dict) tuples."""
    events: list[tuple[str, dict]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        event = None
        data = None
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:") :].strip())
        if event is not None:
            events.append((event, data))
    return events


# ---------------------------------------------------------------------------
# Unmounted contract
# ---------------------------------------------------------------------------
def test_router_absent_returns_404():
    """With CHAT_ENABLED=false the router is never included, so /chat/* 404s."""
    app = FastAPI()  # deliberately no chat_router
    client = TestClient(app)
    assert client.get("/chat/conversations").status_code == 404
    assert client.post("/chat/conversations", json={}).status_code == 404


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
def test_create_list_get_conversation(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])

    r = client.post("/chat/conversations", json={"title": "Q3 pipeline"})
    assert r.status_code == 201
    cid = r.json()["conversation_id"]
    assert cid

    listing = client.get("/chat/conversations")
    assert listing.status_code == 200
    rows = listing.json()
    assert len(rows) == 1
    assert rows[0]["conversation_id"] == cid
    assert rows[0]["title"] == "Q3 pipeline"

    hist = client.get(f"/chat/conversations/{cid}")
    assert hist.status_code == 200
    body = hist.json()
    assert body["conversation_id"] == cid
    assert body["messages"] == []


def test_create_conversation_without_title(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    r = client.post("/chat/conversations", json={})
    assert r.status_code == 201
    cid = r.json()["conversation_id"]
    assert client.get(f"/chat/conversations/{cid}").json()["title"] is None


def test_get_missing_conversation_404(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    r = client.get(f"/chat/conversations/{uuid.uuid4()}")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# SSE message endpoint
# ---------------------------------------------------------------------------
def test_post_message_streams_honest_refusal(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    cid = client.post("/chat/conversations", json={}).json()["conversation_id"]

    r = client.post(
        f"/chat/conversations/{cid}/messages",
        json={"content": "What did we decide about pricing?"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse(r.text)
    kinds = [e for e, _ in events]
    assert "token" in kinds
    assert kinds[-1] == "done"

    # Reassembled token deltas equal the honest refusal (no mock, no US call).
    # The seeded member has no meetings, so the answer engine (NUM-1366) refuses
    # without retrieving — grounded:false, no sources.
    answer = "".join(d["delta"] for e, d in events if e == "token")
    assert answer == REFUSAL_MESSAGE

    done = events[-1][1]
    assert done["grounded"] is False
    assert done["sources"] == []
    assert done["message_id"]


def test_post_message_persists_both_turns(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    cid = client.post("/chat/conversations", json={}).json()["conversation_id"]
    client.post(
        f"/chat/conversations/{cid}/messages", json={"content": "hello there"}
    )

    hist = client.get(f"/chat/conversations/{cid}").json()
    msgs = hist["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "hello there"
    assert msgs[1]["content"] == REFUSAL_MESSAGE
    assert msgs[1]["grounded"] is False
    assert msgs[1]["sources"] == []


def test_post_empty_content_rejected(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    cid = client.post("/chat/conversations", json={}).json()["conversation_id"]
    # Pydantic min_length rejects "" before the handler.
    assert (
        client.post(f"/chat/conversations/{cid}/messages", json={"content": ""}).status_code
        == 422
    )
    # Whitespace-only is caught inside the handler.
    assert (
        client.post(
            f"/chat/conversations/{cid}/messages", json={"content": "   "}
        ).status_code
        == 422
    )


def test_post_message_to_missing_conversation_404(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a1"])
    r = client.post(
        f"/chat/conversations/{uuid.uuid4()}/messages", json={"content": "hi"}
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Scope guard — cross-workspace and cross-user (own-conversations-only)
# ---------------------------------------------------------------------------
def test_other_workspace_cannot_read_conversation(seeded):
    owner = _make_client(seeded["ws_a"], seeded["user_a1"])
    cid = owner.post("/chat/conversations", json={"title": "secret"}).json()[
        "conversation_id"
    ]

    intruder = _make_client(seeded["ws_b"], seeded["user_b"])
    assert intruder.get(f"/chat/conversations/{cid}").status_code == 404
    assert intruder.get("/chat/conversations").json() == []


def test_same_workspace_peer_cannot_read_conversation(seeded):
    """own-conversations-only: user_a2 shares the workspace but not the thread."""
    owner = _make_client(seeded["ws_a"], seeded["user_a1"])
    cid = owner.post("/chat/conversations", json={}).json()["conversation_id"]
    owner.post(f"/chat/conversations/{cid}/messages", json={"content": "hi"})

    peer = _make_client(seeded["ws_a"], seeded["user_a2"])
    assert peer.get(f"/chat/conversations/{cid}").status_code == 404
    assert peer.get("/chat/conversations").json() == []
    # ...and cannot append to it either.
    assert (
        peer.post(
            f"/chat/conversations/{cid}/messages", json={"content": "peek"}
        ).status_code
        == 404
    )


def test_list_is_user_scoped_within_workspace(seeded):
    a1 = _make_client(seeded["ws_a"], seeded["user_a1"])
    a2 = _make_client(seeded["ws_a"], seeded["user_a2"])
    a1.post("/chat/conversations", json={"title": "a1-thread"})
    a2.post("/chat/conversations", json={"title": "a2-thread"})

    a1_titles = [c["title"] for c in a1.get("/chat/conversations").json()]
    a2_titles = [c["title"] for c in a2.get("/chat/conversations").json()]
    assert a1_titles == ["a1-thread"]
    assert a2_titles == ["a2-thread"]
