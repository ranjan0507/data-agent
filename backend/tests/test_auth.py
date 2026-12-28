def test_register_login_and_me(client):
    register = client.post(
        "/auth/register",
        json={"email": "auth-test@example.com", "password": "password123"},
    )
    assert register.status_code == 201

    login = client.post(
        "/auth/login",
        json={"email": "auth-test@example.com", "password": "password123"},
    )

    assert login.status_code == 200
    token = login.json()["access_token"]

    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert me.status_code == 200
    assert me.json()["email"] == "auth-test@example.com"


def test_me_requires_authentication(client):
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_duplicate_registration_and_invalid_login(client):
    credentials = {"email": "Test@example.com", "password": "password123"}
    assert client.post("/auth/register", json=credentials).status_code == 201
    credentials["email"] = "test@example.com"
    duplicate = client.post("/auth/register", json=credentials)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "An account with this email already exists"

    credentials["password"] = "wrong-password"
    login = client.post("/auth/login", json=credentials)
    assert login.status_code == 401
    assert login.headers["WWW-Authenticate"] == "Bearer"
    assert login.json()["detail"] == "Incorrect email or password"
