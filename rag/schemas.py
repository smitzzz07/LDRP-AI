from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, EmailStr


class SignupRequest(BaseModel):
    name: str
    email: EmailStr
    password: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    captcha_token: str
    captcha_answer: str = ""
    remember_me: bool = False


class CaptchaResponse(BaseModel):
    question: str | None = None
    captcha_token: str | None = None
    site_key: str | None = None


class AuthResponse(BaseModel):
    message: str
    access_token: str
    token_type: str = "bearer"
    user_id: int
    name: str
    email: str


class UserResponse(BaseModel):
    id: int
    name: str
    email: str


class ChatRequest(BaseModel):
    question: str
    conversation_id: Optional[int] = None


class PDFChatRequest(BaseModel):
    question: str = ""
    document_id: str | None = None


class ChatMessageResponse(BaseModel):
    id: int
    role: str
    content: str
    sources: list[Any] = []
    created_at: datetime


class ConversationSummary(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationDetail(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[ChatMessageResponse]\

class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str
    reset_token: str | None = None


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str
