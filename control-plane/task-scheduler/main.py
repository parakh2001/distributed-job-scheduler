import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pwdlib import PasswordHash

from app.api.auth import router as auth_router
from app.core.security import AccessTokens
from app.repositories.users import InMemoryUserRepository
from app.services.auth import AuthService


@asynccontextmanager
async def lifespan(app: FastAPI):
    tokens = AccessTokens(os.environ.get("JWT_SECRET", ""))
    app.state.auth_service = AuthService(
        users=InMemoryUserRepository(),
        passwords=PasswordHash.recommended(),
        tokens=tokens,
    )
    yield


app = FastAPI(lifespan=lifespan)
app.include_router(auth_router, prefix="/api/v1")


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Validation errors can contain raw request values, including passwords.
    details = [
        {key: error[key] for key in ("loc", "msg", "type")}
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": details}
    )


@app.get("/")
async def root():
    return {"message": "hello world"}
