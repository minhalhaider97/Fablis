import secrets
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from fastapi import APIRouter, BackgroundTasks, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, model_validator
from uuid6 import uuid7

from app.platform.identity.security import (
    Db,
    User,
    issue_session,
    passwords,
    token_hash,
    verify_password,
)
from app.platform.persistence.database import one, query
from app.platform.shared.errors import problem

router = APIRouter(tags=["auth"])


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class Registration(Credentials):
    display_name: str = Field(min_length=1, max_length=100)


class EmailInput(BaseModel):
    email: EmailStr


class TokenInput(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class ResetInput(TokenInput):
    password: str = Field(min_length=10, max_length=128)


def send_local_email(email: str, subject: str, link: str):
    import os

    message = EmailMessage()
    message["From"] = "FABLIS <noreply@fablis.local>"
    message["To"], message["Subject"] = email, subject
    message.set_content(f"{subject}\n\n{link}\n\nThis link expires in one hour.")
    with smtplib.SMTP(os.environ.get("SMTP_HOST", "mailpit"), 1025, timeout=10) as smtp:
        smtp.send_message(message)


async def email_token(db, user_id, email, purpose, tasks):
    import os

    token = secrets.token_urlsafe(40)
    await query(
        db,
        """INSERT INTO auth_tokens(id,user_id,purpose,token_hash,expires_at)
        VALUES (:id,:user,:purpose,:hash,:expires)""",
        id=uuid7(),
        user=user_id,
        purpose=purpose,
        hash=token_hash(token),
        expires=datetime.now(UTC) + timedelta(hours=1),
    )
    route = "verify-email" if purpose == "verify_email" else "reset"
    link = os.environ.get("APP_ORIGIN", "http://localhost:3000") + f"/{route}?token={token}"
    tasks.add_task(
        send_local_email,
        str(email),
        "Verify your email" if route == "verify-email" else "Reset your password",
        link,
    )


@router.post("/auth/register", status_code=201)
async def register(body: Registration, db: Db, tasks: BackgroundTasks):
    if await one(db, "SELECT id FROM users WHERE email=:email", email=str(body.email)):
        problem(409, "email_exists", "An account with this email already exists")
    user_id = uuid7()
    await query(
        db,
        """INSERT INTO users(id,email,password_hash,display_name)
        VALUES (:id,:email,:password,:name)""",
        id=user_id,
        email=str(body.email),
        password=passwords.hash(body.password),
        name=body.display_name.strip(),
    )
    await email_token(db, user_id, body.email, "verify_email", tasks)
    return {"message": "Check your email to verify your account"}


@router.post("/auth/email/verify")
async def verify(body: TokenInput, db: Db):
    record = await one(
        db,
        """UPDATE auth_tokens SET used_at=now()
        WHERE token_hash=:hash AND purpose='verify_email' AND used_at IS NULL AND expires_at>now()
        RETURNING user_id""",
        hash=token_hash(body.token),
    )
    if not record:
        problem(422, "invalid_token", "Verification link is invalid or expired")
    await query(db, "UPDATE users SET email_verified_at=now() WHERE id=:id", id=record["user_id"])
    return {"message": "Email verified. You can sign in."}


@router.post("/auth/login")
async def login(body: Credentials, db: Db, response: Response):
    user = await one(
        db, "SELECT * FROM users WHERE email=:email AND status='active'", email=str(body.email)
    )
    if (
        not user
        or not user["password_hash"]
        or not verify_password(user["password_hash"], body.password)
    ):
        problem(401, "unauthenticated", "Email or password is incorrect")
    if not user["email_verified_at"]:
        problem(403, "email_unverified", "Verify your email before signing in")
    await issue_session(db, user["id"], response)
    await query(db, "UPDATE users SET last_login_at=now() WHERE id=:id", id=user["id"])
    return {"id": user["id"], "email": user["email"], "display_name": user["display_name"]}


@router.post("/auth/refresh")
async def refresh(request: Request, response: Response, db: Db):
    refresh_token = request.cookies.get("dl_refresh", "")
    csrf = request.cookies.get("dl_csrf")
    import hmac

    if not csrf or not hmac.compare_digest(csrf, request.headers.get("X-CSRF-Token", "")):
        problem(403, "csrf_failed", "Refresh the page and try again")
    old = await one(
        db,
        "SELECT * FROM sessions WHERE token_hash=:hash FOR UPDATE",
        hash=token_hash(refresh_token),
    )
    if not old:
        problem(401, "unauthenticated", "Session expired")
    if old["revoked_at"] or old["replaced_by"]:
        await query(
            db,
            "UPDATE sessions SET revoked_at=now() WHERE family_id=:family",
            family=old["family_id"],
        )
        await db.commit()
        problem(401, "session_reused", "Session revoked. Sign in again.")
    if old["expires_at"] < datetime.now(UTC):
        problem(401, "unauthenticated", "Session expired")
    new = await issue_session(db, old["user_id"], response, old["family_id"])
    await query(
        db,
        "UPDATE sessions SET revoked_at=now(),replaced_by=:new WHERE id=:id",
        new=new,
        id=old["id"],
    )
    return {"message": "Session refreshed"}


@router.post("/auth/logout")
async def logout(db: Db, user: User, request: Request, response: Response):
    old = await one(
        db,
        "SELECT family_id FROM sessions WHERE token_hash=:hash",
        hash=token_hash(request.cookies.get("dl_refresh", "")),
    )
    if old:
        await query(
            db,
            "UPDATE sessions SET revoked_at=now() WHERE family_id=:family",
            family=old["family_id"],
        )
    for cookie in ["dl_access", "dl_refresh", "dl_csrf"]:
        response.delete_cookie(cookie, path="/")
    return {"message": "Signed out"}


@router.get("/me")
async def me(user: User):
    return user


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    locale: str | None = Field(
        default=None, pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$", max_length=35
    )
    avatar_url: HttpUrl | None = None

    @model_validator(mode="after")
    def valid_changes(self):
        if any(
            getattr(self, key) is None for key in self.model_fields_set & {"display_name", "locale"}
        ):
            raise ValueError("Name and locale cannot be null")
        if self.avatar_url is not None and self.avatar_url.scheme != "https":
            raise ValueError("Avatar URL must use HTTPS")
        return self


@router.patch("/me")
async def update_profile(body: ProfilePatch, db: Db, user: User):
    if user.get("api_key_workspace_id"):
        problem(403, "forbidden", "Profile changes require a browser session")
    return await one(
        db,
        """UPDATE users SET display_name=COALESCE(:name,display_name),
        locale=COALESCE(:locale,locale),
        avatar_url=CASE WHEN :avatar_set THEN :avatar ELSE avatar_url END
        WHERE id=:id RETURNING id,email,display_name,locale,avatar_url""",
        id=user["id"],
        name=body.display_name,
        locale=body.locale,
        avatar_set="avatar_url" in body.model_fields_set,
        avatar=str(body.avatar_url) if body.avatar_url else None,
    )


@router.post("/auth/password/forgot")
async def forgot(body: EmailInput, db: Db, tasks: BackgroundTasks):
    user = await one(db, "SELECT id,email FROM users WHERE email=:email", email=str(body.email))
    if user:
        await email_token(db, user["id"], user["email"], "reset_password", tasks)
    return {"message": "If the account exists, a reset link has been sent"}


@router.post("/auth/password/reset")
async def reset(body: ResetInput, db: Db):
    token = await one(
        db,
        """UPDATE auth_tokens SET used_at=now() WHERE token_hash=:hash
        AND purpose='reset_password' AND used_at IS NULL AND expires_at>now()
        RETURNING user_id""",
        hash=token_hash(body.token),
    )
    if not token:
        problem(422, "invalid_token", "Password reset link is invalid or expired")
    await query(
        db,
        "UPDATE users SET password_hash=:password WHERE id=:id",
        password=passwords.hash(body.password),
        id=token["user_id"],
    )
    await query(db, "UPDATE sessions SET revoked_at=now() WHERE user_id=:id", id=token["user_id"])
    return {"message": "Password reset. Sign in with your new password."}
