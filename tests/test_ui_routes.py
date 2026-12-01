"""The reviewer UI's read endpoints and demo controls, driven through the HTTP API."""
import base64

import pytest
from fastapi.testclient import TestClient

from invoiceflow.api import create_api
from invoiceflow.app import build_app
from invoiceflow.config import ROOT


@pytest.fixture
def client(tmp_path):
    return TestClient(create_api(build_app(var=tmp_path / "var", extractor="heuristic", reset=True)))


def test_ui_is_served_and_config_lists_users_and_routing(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui/"
    assert "Invoice Flow" in client.get("/ui/").text
    cfg = client.get("/ui-config").json()
    assert {u["user_id"] for u in cfg["users"]} == {"alice", "bob", "carol"}
    assert cfg["route_by_code"]["PRICE_VARIANCE"] == "PO_DISCREPANCY"
    assert any(r["id"] == "DUP-001" for r in client.get("/rules").json())


def test_corpus_sample_flows_through_and_summary_text_and_original_are_readable(client):
    corpus = {c["corpus"]: c for c in client.get("/corpus").json()}
    tc11 = next(i for i in corpus["sample_inv"]["items"] if i["file"] == "11_TC-11.json")
    assert tc11["documents"][0]["expected_route"] == "PO_DISCREPANCY" and not tc11["received"]
    client.post("/corpus/ingest", json={"corpus": "sample_inv", "file": "11_TC-11.json"}).raise_for_status()
    s = client.get("/cases-summary").json()[0]
    assert (s["route"], s["open_codes"], s["invoice_number"]) == ("PO_DISCREPANCY", ["PRICE_VARIANCE"], "NW-89111")
    text = client.get(f"/cases/{s['id']}/text").json()
    assert text["method"] == "text_layer" and "NW-89111" in text["pages"][0]
    orig = client.get(f"/cases/{s['id']}/original")
    assert orig.status_code == 200 and orig.content[:4] == b"%PDF"
    assert any(i["received"] for i in client.get("/corpus").json()[0]["items"])


def test_review_through_api_after_ui_endpoints(client):
    client.post("/corpus/ingest", json={"corpus": "sample_inv", "file": "11_TC-11.json"})
    cid = client.get("/cases-summary").json()[0]["id"]
    assert client.get("/review-queue").json()[0]["issues"][0]["approvable_by"] == "ap_specialist"
    denied = client.post(f"/cases/{cid}/approvals", headers={"X-User": "carol"},
                         json={"code": "PRICE_VARIANCE", "reason": "agreed with buyer"})
    assert denied.status_code == 409
    ok = client.post(f"/cases/{cid}/approvals", headers={"X-User": "alice"},
                     json={"code": "PRICE_VARIANCE", "reason": "agreed with buyer"})
    assert ok.status_code == 200
    s = client.get("/cases-summary").json()[0]
    assert s["state"] == "SUBMITTED" and s["p2p_ref"] and s["human_touched"]


def test_upload_and_fault_controls(client):
    pdf = (ROOT / "sample_inv" / "documents" / "TC-01_happy_path_acme_po1001.pdf").read_bytes()
    r = client.post("/documents", json={"filename": "x.pdf", "content_base64": base64.b64encode(pdf).decode()})
    assert r.status_code == 200
    assert client.get("/cases-summary").json()[0]["route"] == "AUTO_SUBMIT"
    assert client.post("/documents", json={"filename": "x.exe", "content_base64": ""}).status_code == 400
    client.post("/p2p/faults", json={"kind": "unavailable", "match": "INV-2026-9999"})
    assert client.get("/p2p/faults").json() == [{"kind": "unavailable", "match": "INV20269999", "remaining": 1}]


def test_retry_submission_route_after_a_lost_p2p_reply(client):
    client.post("/p2p/faults", json={"kind": "drop_response", "match": "NW-89135"})
    r = client.post("/corpus/ingest", json={"corpus": "sample_inv", "file": "34_TC-35.json"})
    assert r.status_code == 200
    s = client.get("/cases-summary").json()[0]
    cid = s["id"]
    assert s["state"] == "P2P_ERROR" and len(client.get("/p2p/invoices").json()) == 1
    url, body = f"/cases/{cid}/retry-submission", {"reason": "reply was lost"}
    assert client.post(url, json=body).status_code == 422                       # X-User header is required
    for user in ("alice", "carol"):
        assert client.post(url, headers={"X-User": user}, json=body).status_code == 409
    assert client.post(url, headers={"X-User": "bob"}, json={"reason": ""}).status_code == 409
    ok = client.post(url, headers={"X-User": "bob"}, json=body)
    assert ok.status_code == 200
    s = client.get("/cases-summary").json()[0]
    assert s["state"] == "SUBMITTED" and s["p2p_ref"] and len(client.get("/p2p/invoices").json()) == 1
    assert client.post(url, headers={"X-User": "bob"}, json=body).status_code == 409   # no longer in P2P error


def test_unknown_sample_and_path_escape_are_refused(client):
    assert client.post("/corpus/ingest", json={"corpus": "sample_inv", "file": "../labels.json"}).status_code == 404
    assert client.post("/corpus/ingest", json={"corpus": "nope", "file": "x"}).status_code == 404
