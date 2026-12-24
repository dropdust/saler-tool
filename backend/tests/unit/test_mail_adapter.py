"""T105 单元测试：SMTP 适配器——出信构造 / 错误分类映射 / 脱敏（FR-040~043）。

离线：以假 aiosmtplib.SMTP 类注入（不触网）。
"""

from __future__ import annotations

import aiosmtplib
import pytest

from saler.providers.errors import ErrorKind, ProviderError
from saler.providers.mail.base import Attachment, InlineImage, OutgoingMail
from saler.providers.mail.smtp import SmtpMailSender, create_smtp_sender

SECRET = "s3cret-app-password"


class FakeSMTP:
    """aiosmtplib.SMTP 替身：async 上下文管理器，可注入连接/登录/发送失败。"""

    instances: list[FakeSMTP] = []
    fail_connect: Exception | None = None
    fail_login: Exception | None = None
    fail_send: Exception | None = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.logged_in: tuple[str, str] | None = None
        self.sent: list = []
        FakeSMTP.instances.append(self)

    async def __aenter__(self):
        if FakeSMTP.fail_connect is not None:
            raise FakeSMTP.fail_connect
        return self

    async def __aexit__(self, *exc):
        return False

    async def login(self, username: str, password: str):
        if FakeSMTP.fail_login is not None:
            raise FakeSMTP.fail_login
        self.logged_in = (username, password)

    async def send_message(self, message):
        if FakeSMTP.fail_send is not None:
            raise FakeSMTP.fail_send
        self.sent.append(message)


@pytest.fixture(autouse=True)
def _reset_fake():
    FakeSMTP.instances = []
    FakeSMTP.fail_connect = None
    FakeSMTP.fail_login = None
    FakeSMTP.fail_send = None
    yield


def make_sender(**overrides) -> SmtpMailSender:
    kwargs = {
        "host": "smtp.example.com",
        "port": 465,
        "security": "ssl",
        "username": "alice@example.com",
        "secret": SECRET,
        "from_name": "Alice",
        "from_addr": "alice@example.com",
        "reply_to": "sales@example.com",
    }
    kwargs.update(overrides)
    return SmtpMailSender(smtp_class=FakeSMTP, **kwargs)


def out_mail(**overrides) -> OutgoingMail:
    kwargs = {
        "from_name": "Alice",
        "from_addr": "alice@example.com",
        "to": "bob@buyer.example",
        "subject": "Power fittings catalog",
        "body_text": "Hello Bob",
        "body_html": "<p>Hello Bob</p>",
    }
    kwargs.update(overrides)
    return OutgoingMail(**kwargs)


class TestSend:
    def test_send_builds_message_and_returns_id(self):
        sender = make_sender()
        result = sender.send(message=out_mail())
        assert result.message_id  # 非空
        smtp = FakeSMTP.instances[0]
        assert smtp.logged_in == ("alice@example.com", SECRET)
        message = smtp.sent[0]
        assert message["To"] == "bob@buyer.example"
        assert message["Subject"] == "Power fittings catalog"
        assert "alice@example.com" in message["From"]
        assert "Alice" in message["From"]
        assert message["Reply-To"] == "sales@example.com"

    def test_send_uses_starttls_and_plain_port_config(self):
        sender = make_sender(security="starttls", port=587)
        sender.send(message=out_mail())
        smtp = FakeSMTP.instances[0]
        assert smtp.kwargs["hostname"] == "smtp.example.com"
        assert smtp.kwargs["port"] == 587
        assert smtp.kwargs.get("start_tls") is True
        assert smtp.kwargs.get("use_tls") in (False, None)

    def test_auth_error_maps_and_redacts_secret(self):
        FakeSMTP.fail_login = aiosmtplib.SMTPAuthenticationError(535, b"bad credentials")
        sender = make_sender()
        with pytest.raises(ProviderError) as excinfo:
            sender.send(message=out_mail())
        err = excinfo.value
        assert err.kind == ErrorKind.AUTH
        assert err.retryable is False
        assert SECRET not in str(err)
        assert SECRET not in (err.detail or "")

    def test_recipient_refused_maps(self):
        FakeSMTP.fail_send = aiosmtplib.SMTPRecipientsRefused(
            {"bob@buyer.example": (550, b"no such user")}
        )
        with pytest.raises(ProviderError) as excinfo:
            make_sender().send(message=out_mail())
        assert excinfo.value.kind == ErrorKind.RECIPIENT_REJECTED
        assert excinfo.value.retryable is False

    def test_timeout_maps(self):
        FakeSMTP.fail_login = TimeoutError()
        with pytest.raises(ProviderError) as excinfo:
            make_sender().send(message=out_mail())
        assert excinfo.value.kind == ErrorKind.TIMEOUT
        assert excinfo.value.retryable is True

    def test_connect_failure_maps_network(self):
        FakeSMTP.fail_connect = OSError("connection refused")
        with pytest.raises(ProviderError) as excinfo:
            make_sender().send(message=out_mail())
        assert excinfo.value.kind == ErrorKind.NETWORK
        assert excinfo.value.retryable is True

    def test_server_error_maps(self):
        FakeSMTP.fail_send = aiosmtplib.SMTPResponseException(451, b"try later")
        with pytest.raises(ProviderError) as excinfo:
            make_sender().send(message=out_mail())
        assert excinfo.value.kind == ErrorKind.SERVER
        assert excinfo.value.retryable is True


class TestVerify:
    def test_verify_ok(self):
        result = make_sender().verify()
        assert result.ok is True
        assert "smtp.example.com" in result.detail

    def test_verify_auth_failure_returns_not_ok_without_secret(self):
        FakeSMTP.fail_login = aiosmtplib.SMTPAuthenticationError(535, b"invalid")
        result = make_sender().verify()
        assert result.ok is False
        assert "auth" in result.detail
        assert SECRET not in result.detail

    def test_verify_network_failure(self):
        FakeSMTP.fail_connect = OSError("no route")
        result = make_sender().verify()
        assert result.ok is False


class TestLimits:
    def test_send_limit_hint_from_config(self):
        assert make_sender(limit_hint=500).send_limit_hint() == 500

    def test_send_limit_hint_none_by_default(self):
        assert make_sender().send_limit_hint() is None


# ---------- 正文内嵌图片与普通附件（010-email-inline-images） ----------

KIND = b"\x89PNG\r\n\x1a\ninline-sample"
CID = "asset-1@saler.local"


def _parts_of_type(message, content_type: str):
    return [part for part in message.walk() if part.get_content_type() == content_type]


def _inline_mail(**overrides):
    kwargs = {
        "body_text": "Hello plain only",
        "body_html": f'<p>Hello <img src="cid:{CID}" alt="Sample"></p>',
        "inline_images": [
            InlineImage(
                cid=CID,
                data=KIND,
                content_type="image/png",
                filename="sample.png",
                alt="Sample",
            )
        ],
    }
    kwargs.update(overrides)
    return out_mail(**kwargs)


class TestMimeInlineImagesAndAttachments:
    def test_inline_images_build_related_cid_and_attachment_copy(self):
        message = make_sender()._build_message(
            _inline_mail(
                attachments=[
                    Attachment(filename="doc.pdf", data=b"%PDF-1.4", content_type="application/pdf")
                ]
            )
        )
        assert message.get_content_type() == "multipart/mixed"
        root_types = [part.get_content_type() for part in message.get_payload()]
        assert "multipart/alternative" in root_types
        assert "application/pdf" in root_types

        plain = message.get_body(("plain",))
        assert plain is not None
        assert plain.get_content().strip() == "Hello plain only"
        assert "Hello plain only" in plain.get_content()
        assert "<p>" not in plain.get_content()
        assert "inline-sample" not in plain.get_content()

        html = message.get_body(("html",))
        assert html is not None
        assert f"cid:{CID}" in html.get_content()

        related = _parts_of_type(message, "multipart/related")
        assert len(related) == 1
        related_parts = related[0].get_payload()
        assert [part.get_content_type() for part in related_parts][0] == "text/html"

        image_parts = _parts_of_type(message, "image/png")
        inline_parts = [
            part
            for part in image_parts
            if "inline" in (part.get("Content-Disposition") or "").lower()
        ]
        assert len(inline_parts) == 1
        inline_part = inline_parts[0]
        assert inline_part["Content-ID"] == f"<{CID}>"
        assert "inline" in (inline_part.get("Content-Disposition") or "").lower()
        assert inline_part.get_payload(decode=True) == KIND

        attachment_parts = [
            part
            for part in image_parts
            if "attachment" in (part.get("Content-Disposition") or "").lower()
        ]
        assert len(attachment_parts) == 1
        assert attachment_parts[0].get_payload(decode=True) == KIND
        assert attachment_parts[0].get_filename() == "sample.png"

        pdf_parts = _parts_of_type(message, "application/pdf")
        assert len(pdf_parts) == 1
        assert "attachment" in (pdf_parts[0].get("Content-Disposition") or "").lower()
        assert pdf_parts[0].get_payload(decode=True) == b"%PDF-1.4"

    def test_attach_inline_images_can_be_disabled(self):
        sender = make_sender(attach_inline_images=False)
        assert sender.attach_inline_images is False
        message = sender._build_message(_inline_mail())
        assert message.get_content_type() == "multipart/alternative"
        image_parts = _parts_of_type(message, "image/png")
        assert len(image_parts) == 1
        assert "inline" in (image_parts[0].get("Content-Disposition") or "").lower()
        assert not any(
            "attachment" in (part.get("Content-Disposition") or "").lower()
            for part in image_parts
        )

    def test_factory_reads_attach_inline_images_config(self):
        default_sender = create_smtp_sender(
            config={"host": "smtp.example.com", "port": 465, "username": "u@example.com"},
            secret="s",
        )
        assert default_sender.attach_inline_images is True

        disabled = create_smtp_sender(
            config={
                "host": "smtp.example.com",
                "port": 465,
                "username": "u@example.com",
                "attach_inline_images": False,
            },
            secret="s",
        )
        assert disabled.attach_inline_images is False

    def test_without_images_structure_is_unchanged(self):
        sender = make_sender()
        message = sender._build_message(out_mail())
        assert message.get_content_type() == "multipart/alternative"
        assert [part.get_content_type() for part in message.get_payload()] == [
            "text/plain",
            "text/html",
        ]

        html_only = sender._build_message(out_mail(body_text=None))
        assert html_only.get_content_type() == "text/html"
        assert html_only.get_content().strip() == "<p>Hello Bob</p>"

    def test_plain_attachments_without_images_build_mixed(self):
        message = make_sender()._build_message(
            out_mail(
                attachments=[
                    Attachment(filename="doc.pdf", data=b"%PDF-1.4", content_type="application/pdf")
                ]
            )
        )
        assert message.get_content_type() == "multipart/mixed"
        root_types = [part.get_content_type() for part in message.get_payload()]
        assert "multipart/alternative" in root_types
        assert "application/pdf" in root_types
