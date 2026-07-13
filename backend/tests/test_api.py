"""API endpoint tests."""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_check(client: AsyncClient):
    """Test health check endpoint."""
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "version" in data


@pytest.mark.asyncio
async def test_root_endpoint(client: AsyncClient):
    """Test root endpoint."""
    response = await client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert "name" in data
    assert data["name"] == "Financial Intelligence OS"


@pytest.mark.asyncio
async def test_register_user(client: AsyncClient):
    """Test user registration."""
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "testpassword123",
            "full_name": "Test User",
            "role": "analyst",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == "test@example.com"
    assert data["full_name"] == "Test User"


@pytest.mark.asyncio
async def test_login_user(client: AsyncClient):
    """Test user login."""
    # First register
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "login@example.com",
            "password": "testpassword123",
            "full_name": "Login User",
        },
    )
    
    # Then login
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": "login@example.com",
            "password": "testpassword123",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"


@pytest.mark.asyncio
async def test_create_event(client: AsyncClient):
    """Test event creation."""
    # Register and login
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "event@example.com",
            "password": "testpassword123",
            "full_name": "Event User",
        },
    )
    
    login_response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": "event@example.com",
            "password": "testpassword123",
        },
    )
    token = login_response.json()["access_token"]
    
    # Create event
    response = await client.post(
        "/api/v1/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "title": "Test Financial Event",
            "summary": "A test event for unit testing",
            "event_type": "market",
            "severity": "high",
            "event_date": "2024-01-15T10:00:00Z",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Test Financial Event"
    assert data["event_type"] == "market"


@pytest.mark.asyncio
async def test_list_events(client: AsyncClient):
    """Test listing events."""
    # Register and login
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "list@example.com",
            "password": "testpassword123",
            "full_name": "List User",
        },
    )
    
    login_response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": "list@example.com",
            "password": "testpassword123",
        },
    )
    token = login_response.json()["access_token"]
    
    # Create an event first
    await client.post(
        "/api/v1/events",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "title": "List Test Event",
            "event_type": "economic",
            "event_date": "2024-01-15T10:00:00Z",
        },
    )
    
    # List events
    response = await client.get(
        "/api/v1/events",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert "total" in data
    assert len(data["items"]) >= 1
