"""The Wingspan research route is read-only and owner (ADMIN) only."""

from datetime import date, datetime, timezone

from sqlalchemy import select

from apps.api.auth import Role
from packages.database.models import User, WingspanForecast


def _token(client, email: str, admin: bool) -> str:
    client.post("/auth/register", json={"email": email, "password": "a-strong-test-password"})
    if admin:
        with client.app.state.test_session_factory() as session:
            user = session.scalar(select(User).where(User.email == email))
            user.role = Role.ADMIN.value
            session.commit()
    login = client.post("/auth/login", json={"email": email, "password": "a-strong-test-password"})
    return login.json()["access_token"]


def test_route_needs_a_login_and_the_owner_role(client):
    assert client.get("/analytics/wingspan").status_code == 401
    viewer = _token(client, "viewer@example.com", admin=False)
    assert client.get("/analytics/wingspan",
                      headers={"Authorization": f"Bearer {viewer}"}).status_code == 403
    assert client.post("/analytics/wingspan").status_code in (401, 405)


def test_owner_sees_the_label_and_unavailable_until_a_forecast_exists(client):
    owner = _token(client, "owner@example.com", admin=True)
    headers = {"Authorization": f"Bearer {owner}"}
    body = client.get("/analytics/wingspan", headers=headers).json()
    assert body["label"].startswith("Simulated statistical estimate for research")
    first = body["models"][0]["indices"][0]
    assert first["unavailable"] == "no forecast issued yet"
    with client.app.state.test_session_factory() as session:
        session.add(WingspanForecast(
            index_code="NIFTY", target_session=date.today(), model_version="wingspan-v1",
            issued_at=datetime.now(timezone.utc), spec_digest="s" * 64, code_digest="c" * 64,
            status="ABSTAINED", abstention_reason="latest_session_unconfirmed",
            outputs={"label": "x"}))
        session.commit()
    body = client.get("/analytics/wingspan", headers=headers).json()
    nifty = body["models"][0]["indices"][0]
    assert nifty["unavailable"] == "latest forecast abstained: latest_session_unconfirmed"
