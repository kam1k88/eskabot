"""Лёгкие подделки объектов Telegram (заполняются только используемые поля)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class FakeUser:
    id: int = 111
    first_name: str = "Tester"
    username: Optional[str] = "tester"


@dataclass
class FakeChat:
    id: int = -1002003004000
    type: str = "channel"  # channel | private | group | supergroup


@dataclass
class FakeFile:
    file_id: str = "AgACAgIAAx0F"
    file_size: Optional[int] = 2048
    duration: Optional[int] = None
    mime_type: Optional[str] = None
    file_name: Optional[str] = None


@dataclass
class FakeMessage:
    message_id: int = 10
    chat: FakeChat = field(default_factory=FakeChat)
    from_user: Optional[FakeUser] = field(default_factory=FakeUser)
    text: Optional[str] = None
    reply_to_message: Optional["FakeMessage"] = None
    voice: Optional[FakeFile] = None
    audio: Optional[FakeFile] = None
    document: Optional[FakeFile] = None
    content_type: str = "text"
