"""邮件发送适配器契约（contracts/provider-adapters.md §3）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from saler.providers.llm.base import TestResult


@dataclass
class InlineImage:
    """正文内嵌图片（HTML 通过 ``cid:`` 引用）。"""

    cid: str
    data: bytes
    content_type: str
    filename: str
    alt: str = ""


@dataclass
class Attachment:
    """普通邮件附件。"""

    filename: str
    data: bytes
    content_type: str = "application/octet-stream"


# 兼容别名（旧命名习惯）
MailAttachment = Attachment


@dataclass
class OutgoingMail:
    from_name: str
    from_addr: str
    to: str
    subject: str
    reply_to: str | None = None
    body_text: str | None = None
    body_html: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    inline_images: list[InlineImage] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)


@dataclass
class SendResult:
    message_id: str


class MailSender(Protocol):
    def verify(self) -> TestResult: ...

    def send(self, *, message: OutgoingMail, timeout_s: float = 60) -> SendResult: ...

    def send_limit_hint(self) -> int | None: ...
