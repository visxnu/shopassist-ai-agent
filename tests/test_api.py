import json

import pytest
from fastapi.testclient import TestClient

from shopassist.api import create_app
from shopassist.db import make_engine
from shopassist.llm import ScriptedLLM
from shopassist.seed import reset_and_seed
from tests.conftest import NOW


@pytest.fixture
def setup(tmp_path):
    engine = make_engine(f"sqlite:///{(tmp_path / 'api.db').as_posix()}")
    reset_and_seed(engine, now=NOW)
    llm = ScriptedLLM([])
    yield TestClient(create_app(llm=llm, engine=engine, now=lambda: NOW)), llm
    engine.dispose()


def events(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.split("\n\n") if line.startswith("data: ")]


def test_full_chat_over_http(setup):
    client, llm = setup
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/customers").json()[0]["name"] == "Anjali Menon"

    conv = client.post("/api/conversations", json={"customer_id": 1}).json()
    llm.script = [[("track_shipment", {"order_id": 1003})], "Your smartwatch arrives on 1 Dec."]
    r = client.post(f"/api/conversations/{conv['conversation_id']}/messages", json={"message": "where's my watch"})
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = events(r)
    assert [e["type"] for e in evs] == ["user", "tool_call", "tool_result", "message", "done"]

    t = client.get(f"/api/conversations/{conv['conversation_id']}").json()
    assert [m["role"] for m in t["messages"]] == ["user", "assistant"]
    assert len(t["trace"]) == 5


def test_unknown_conversation_and_customer(setup):
    client, _ = setup
    assert client.post("/api/conversations", json={"customer_id": 9999}).status_code == 404
    assert client.post("/api/conversations/nope/messages", json={"message": "hi"}).status_code == 404


def test_message_validation(setup):
    client, _ = setup
    cid = client.post("/api/conversations", json={"customer_id": 1}).json()["conversation_id"]
    assert client.post(f"/api/conversations/{cid}/messages", json={"message": ""}).status_code == 422
    assert client.post(f"/api/conversations/{cid}/messages", json={"message": "x" * 2001}).status_code == 422
