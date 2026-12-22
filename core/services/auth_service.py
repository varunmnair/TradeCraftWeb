"""Authentication and user management service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from api import config
from core.auth.context import UserContext
from core.security.jwt import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    hash_token,
)
from core.security.passwords import hash_password, verify_password
from db import models
from db.database import SessionLocal


@dataclass
class LoginResult:
    access_token: str
    refresh_token: str
    user_id: int
    email: str
    role: str
    trading_enabled: bool = False
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    is_premium: bool = False


class AuthService:
    def __init__(self, session_factory=SessionLocal) -> None:
        self._session_factory = session_factory

    def register_user(
        self,
        *,
        email: str,
        password: str,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        phone: Optional[str] = None,
        role: str = "user",
    ) -> UserContext:
        with self._session_factory() as session:
            existing = (
                session.query(models.User)
                .filter(models.User.email == email.lower())
                .first()
            )
            if existing:
                raise ValueError("Email already registered")

            user = models.User(
                email=email.lower(),
                first_name=first_name,
                last_name=last_name,
                phone=phone,
                role=role,
            )
            session.add(user)
            session.flush()

            identity = models.UserIdentity(
                user_id=user.id,
                provider="password",
                password_hash=hash_password(password),
            )
            session.add(identity)
            session.commit()

            return UserContext(
                user_id=user.id,
                email=user.email,
                role=user.role,
            )

    def login(
        self,
        *,
        email: str,
        password: str,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> LoginResult:
        with self._session_factory() as session:
            user = (
                session.query(models.User)
                .filter(models.User.email == email.lower())
                .first()
            )
            if not user:
                raise ValueError("Invalid email or password")

            identity = (
                session.query(models.UserIdentity)
                .filter(
                    models.UserIdentity.user_id == user.id,
                    models.UserIdentity.provider == "password",
                )
                .first()
            )

            if not identity or not identity.password_hash:
                raise ValueError("Invalid email or password")

            if not verify_password(password, identity.password_hash):
                raise ValueError("Invalid email or password")

            if user.role == "admin" and not user.trading_enabled:
                user.trading_enabled = True
                session.commit()

            access_token = create_access_token(
                {
                    "sub": str(user.id),
                    "role": user.role,
                }
            )

            refresh_token_str = create_refresh_token({"sub": str(user.id)})

            token_hash = hash_token(refresh_token_str)
            expires_at = datetime.now(timezone.utc) + timedelta(
                seconds=config.REFRESH_TOKEN_EXPIRES_SECONDS
            )

            refresh_token = models.RefreshToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            session.add(refresh_token)
            session.commit()

            return LoginResult(
                access_token=access_token,
                refresh_token=refresh_token_str,
                user_id=user.id,
                email=user.email,
                role=user.role,
                trading_enabled=user.trading_enabled,
                first_name=user.first_name,
                last_name=user.last_name,
                is_premium=user.is_premium,
            )

    def refresh(
        self,
        refresh_token: str,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> LoginResult:
        with self._session_factory() as session:
            try:
                payload = decode_refresh_token(refresh_token)
            except TokenError:
                raise ValueError("Invalid or expired refresh token")

            user_id = int(payload.get("sub"))
            token_hash = hash_token(refresh_token)

            token_record = (
                session.query(models.RefreshToken)
                .filter(
                    models.RefreshToken.user_id == user_id,
                    models.RefreshToken.token_hash == token_hash,
                )
                .first()
            )

            if not token_record:
                raise ValueError("Invalid refresh token")

            if token_record.revoked_at:
                raise ValueError("Refresh token has been revoked")

            expires_at = token_record.expires_at
            now = datetime.now(timezone.utc)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at < now:
                raise ValueError("Refresh token has expired")

            user = session.get(models.User, user_id)
            if not user:
                raise ValueError("User not found")

            access_token = create_access_token(
                {
                    "sub": str(user.id),
                    "role": user.role,
                }
            )

            new_refresh_token_str = create_refresh_token({"sub": str(user.id)})
            new_token_hash = hash_token(new_refresh_token_str)
            expires_at = datetime.now(timezone.utc) + timedelta(
                seconds=config.REFRESH_TOKEN_EXPIRES_SECONDS
            )

            new_refresh_token = models.RefreshToken(
                user_id=user.id,
                token_hash=new_token_hash,
                expires_at=expires_at,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            session.add(new_refresh_token)

            token_record.revoked_at = datetime.now(timezone.utc)
            session.commit()

            return LoginResult(
                access_token=access_token,
                refresh_token=new_refresh_token_str,
                user_id=user.id,
                email=user.email,
                role=user.role,
                trading_enabled=user.trading_enabled,
                first_name=user.first_name,
                last_name=user.last_name,
                is_premium=user.is_premium,
            )

    def logout(self, refresh_token: str) -> None:
        with self._session_factory() as session:
            try:
                payload = decode_refresh_token(refresh_token)
            except TokenError:
                return

            user_id = int(payload.get("sub"))
            token_hash = hash_token(refresh_token)

            token_record = (
                session.query(models.RefreshToken)
                .filter(
                    models.RefreshToken.user_id == user_id,
                    models.RefreshToken.token_hash == token_hash,
                )
                .first()
            )

            if token_record and not token_record.revoked_at:
                token_record.revoked_at = datetime.now(timezone.utc)
                session.commit()

    def revoke_all_user_tokens(self, user_id: int) -> None:
        with self._session_factory() as session:
            session.query(models.RefreshToken).filter(
                models.RefreshToken.user_id == user_id,
                models.RefreshToken.revoked_at.is_(None),
            ).update({"revoked_at": datetime.now(timezone.utc)})
            session.commit()

    def get_user(self, user_id: int) -> Optional[models.User]:
        with self._session_factory() as session:
            return session.get(models.User, user_id)

    def decode_token(self, token: str) -> UserContext:
        payload = decode_access_token(token)
        user_id = int(payload.get("sub"))
        role = payload.get("role", "user")
        user = self.get_user(user_id)
        if not user:
            raise TokenError("User not found")
        return UserContext(
            user_id=user.id,
            email=user.email,
            role=role,
            trading_enabled=user.trading_enabled,
            is_premium=user.is_premium,
        )

    def get_user_broker_connections(self, user_id: int) -> list[Dict[str, Any]]:
        with self._session_factory() as session:
            connections = (
                session.query(models.BrokerConnection)
                .filter(models.BrokerConnection.user_id == user_id)
                .all()
            )
            return [
                {
                    "id": c.id,
                    "broker_name": c.broker_name,
                    "broker_user_id": c.broker_user_id,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                    "token_updated_at": (
                        c.token_updated_at.isoformat() if c.token_updated_at else None
                    ),
                }
                for c in connections
            ]

    def ensure_dev_user(self) -> UserContext:
        with self._session_factory() as session:
            user = (
                session.query(models.User)
                .filter(models.User.email == "dev@tradecraftx.local")
                .first()
            )
            if not user:
                user = models.User(
                    email="dev@tradecraftx.local",
                    role="admin",
                    trading_enabled=True,
                )
                session.add(user)
                session.commit()
            return UserContext(
                user_id=user.id,
                email=user.email,
                role=user.role,
                is_dev=True,
                trading_enabled=user.trading_enabled,
                is_premium=user.is_premium,
            )

    def bootstrap_admin(self, admin_email: str, password: Optional[str] = None) -> Optional[UserContext]:
        """Bootstrap admin user from environment-based configuration.

        A new admin account requires ``BOOTSTRAP_ADMIN_PASSWORD``. An existing
        user can still be promoted with only ``BOOTSTRAP_ADMIN_EMAIL`` set.
        """
        if not admin_email:
            return None

        import logging

        logger = logging.getLogger("tradecraftx.auth")

        with self._session_factory() as session:
            existing_admin = (
                session.query(models.User).filter(models.User.role == "admin").first()
            )
            if existing_admin:
                logger.info("Admin bootstrap skipped - admin already exists")
                return None

            user = (
                session.query(models.User)
                .filter(models.User.email == admin_email.lower())
                .first()
            )

            if not user:
                if not password:
                    logger.warning(
                        "Admin bootstrap skipped - BOOTSTRAP_ADMIN_PASSWORD is required "
                        "to create a new admin user"
                    )
                    return None

                user = models.User(
                    email=admin_email.lower(),
                    role="admin",
                    trading_enabled=True,
                )
                session.add(user)
                session.flush()

                identity = models.UserIdentity(
                    user_id=user.id,
                    provider="password",
                    password_hash=hash_password(password),
                )
                session.add(identity)

                logger.info(
                    f"Admin bootstrap completed - created user {admin_email} with admin role"
                )
            else:
                user.role = "admin"
                user.trading_enabled = True
                logger.info(
                    f"Admin bootstrap completed - {admin_email} promoted to admin"
                )

            session.commit()

            return UserContext(
                user_id=user.id,
                email=user.email,
                role=user.role,
                trading_enabled=True,
            )

    def _user_to_dict(self, user: models.User) -> dict:
        return {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "trading_enabled": user.trading_enabled,
            "is_premium": user.is_premium,
        }

    def set_user_trading_enabled(
        self, user_id: int, enabled: bool, admin_user_id: int
    ) -> dict:
        """Enable or disable trading for a user. Admin action."""
        with self._session_factory() as session:
            user = session.get(models.User, user_id)
            if not user:
                raise ValueError(f"User {user_id} not found")

            user.trading_enabled = enabled
            session.commit()

            import logging

            logging.getLogger("tradecraftx.auth").info(
                f"Admin action: user {user_id} trading_enabled set to {enabled} by admin {admin_user_id}"
            )

            return self._user_to_dict(user)

    def set_user_premium(
        self, user_id: int, enabled: bool, admin_user_id: int
    ) -> dict:
        """Enable or disable premium for a user. Admin action."""
        with self._session_factory() as session:
            user = session.get(models.User, user_id)
            if not user:
                raise ValueError(f"User {user_id} not found")

            user.is_premium = enabled
            session.commit()

            import logging

            logging.getLogger("tradecraftx.auth").info(
                f"Admin action: user {user_id} is_premium set to {enabled} by admin {admin_user_id}"
            )

            return self._user_to_dict(user)

    def list_users(self) -> list[dict]:
        """List all users. Admin action."""
        with self._session_factory() as session:
            users = session.query(models.User).order_by(models.User.id).all()
            return [self._user_to_dict(u) for u in users]

    def get_user_by_id(self, user_id: int) -> Optional[dict]:
        with self._session_factory() as session:
            user = session.get(models.User, user_id)
            return self._user_to_dict(user) if user else None
