"""Reinstating undoes a suspension — and nothing more.

A helper suspended while still pending approval must come back pending, not
approved: otherwise suspend-then-reinstate is a way round the approval queue.
"""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db, get_principal
from app.core.authz import Principal
from app.core.redis import get_redis
from app.db.base import Base
from app.main import create_app
from app.models.user import Helper, HelperStatus, User, UserRole, UserStatus


class _Redis:
    async def delete(self, *keys):
        return 0


@pytest.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def client(db):
    app = create_app()

    async def _db():
        yield db

    async def _admin():
        return Principal(user_id=uuid.uuid4(), role=UserRole.admin, status=UserStatus.active)

    async def _redis():
        return _Redis()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_principal] = _admin
    app.dependency_overrides[get_redis] = _redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _suspended_helper(db, approved_by):
    user = User(
        email=f"{uuid.uuid4().hex[:8]}@x.com",
        password_hash="x",
        role=UserRole.helper,
        name="H",
        status=UserStatus.suspended,
    )
    user.helper = Helper(status=HelperStatus.suspended, approved_by=approved_by)
    db.add(user)
    await db.commit()
    return user


async def test_a_never_approved_helper_returns_to_the_queue(client, db):
    user = await _suspended_helper(db, approved_by=None)

    resp = await client.post(f"/api/v1/admin/users/{user.id}/reinstate")

    assert resp.status_code == 200
    assert resp.json()["helper_status"] == "pending"
    assert resp.json()["user_status"] == "pending_approval"


async def test_a_previously_approved_helper_is_approved_again(client, db):
    admin = User(
        email="a@x.com", password_hash="x", role=UserRole.admin, name="A",
        status=UserStatus.active,
    )
    db.add(admin)
    await db.commit()
    user = await _suspended_helper(db, approved_by=admin.id)

    resp = await client.post(f"/api/v1/admin/users/{user.id}/reinstate")

    assert resp.json()["helper_status"] == "approved"
    assert resp.json()["user_status"] == "active"
