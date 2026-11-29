def test_security_requires_administrator_and_uses_existing_sessions(client):
    path = "/api/v1/security/credentials"
    assert client.get(path).status_code == 401
    member = client.post("/api/v1/auth/login", json={
        "username": "member-one", "password": "secure-test-member-one-password",
    }).json()
    assert client.get(path, headers={"Authorization": f"Bearer {member['access_token']}"}).status_code == 403
    administrator = client.post("/api/v1/auth/login", json={
        "username": "test-admin", "password": "secure-test-admin-password",
    }).json()
    headers = {"Authorization": f"Bearer {administrator['access_token']}"}
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert administrator["access_token"] not in response.text
    assert {row["method"] for row in response.json()["items"]} >= {"password", "bearer session"}
