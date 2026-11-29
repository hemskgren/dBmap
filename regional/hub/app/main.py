from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import router
from app.db import SessionLocal, init_db
from app.security import bootstrap_accounts


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        bootstrap_accounts(db)
    finally:
        db.close()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="dBmap Regional Hub API",
        version="v1",
        lifespan=lifespan,
        description="Regional identity, Local Hub registry, and synchronized device registry.",
    )
    app.include_router(router)
    return app


app = create_app()
