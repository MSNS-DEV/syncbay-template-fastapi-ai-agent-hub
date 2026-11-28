"""Request and response models (validation lives here)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _clean_line(value: str) -> str:
    return " ".join(value.split())


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(default="", max_length=80)

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_line(v)


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    created_at: datetime


class AuthOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    filename: str
    content_type: str
    size_bytes: int
    status: Literal["queued", "processing", "ready", "failed"]
    error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class SessionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="New chat", max_length=200)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        return _clean_line(v) or "New chat"


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class SourceOut(BaseModel):
    n: int
    document_id: str
    title: str
    heading: str
    snippet: str
    score: float


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: Literal["user", "assistant"]
    content: str
    sources: list[dict[str, Any]] | None
    created_at: datetime


class SessionDetailOut(SessionOut):
    messages: list[MessageOut]


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def _content(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("The question is empty")
        return v


class HealthOut(BaseModel):
    status: Literal["ok", "error"]
    checks: dict[str, str]


class ConfigOut(BaseModel):
    brandName: str  # camelCase: read by the UI as-is
    brandLogoUrl: str
    brandPrimary: str
    llm: Literal["ok", "not_configured", "error"]
    llmDetail: str
    chatModel: str
    embedModel: str
    maxUploadMB: float
    acceptedTypes: list[str]
