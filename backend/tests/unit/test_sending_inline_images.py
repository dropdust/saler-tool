"""T367 单元/集成测试：发送引擎、test-send 与内嵌图片素材解析（010-email-inline-images）。

- email 通道发送前解析 asset 引用 → OutgoingMail.inline_images + 合理纯文本/HTML；
- 总大小 > 3 MiB / 单张 > 1 MiB → 记录 failed(validation)，不调用 SMTP；
- 缺图/文件丢失 → 降级发送并记录日志；
- SMS 通道不受影响；
- channel_service.send_content_test、内容路由 test-send、campaign test-send 均支持图片。
"""

from __future__ import annotations

import asyncio

import pytest

from saler.core.content import assets as asset_service
from saler.core.content import service as content_service
from saler.core.sending import channel_service
from saler.db.models import Company, Contact, SendRecord
from saler.providers.registry import ProviderManifest, registry
from tests.fixtures.fakes.mail_fake import FakeMailSender
from tests.fixtures.fakes.sms_fake import FakeSMSSender

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png_bytes(payload: bytes = b"sample") -> bytes:
    return PNG_MAGIC + payload


def png_of_size(size: int, filler: bytes = b"x") -> bytes:
    assert size >= len(PNG_MAGIC)
    return PNG_MAGIC + filler * (size - len(PNG_MAGIC))


class StubCtx:
    def __init__(self) -> None:
        self.logs: list[str] = []
        self.warn_logs: list[str] = []
        self.progress_events: list[dict] = []

    def log(self, message: str, **extra) -> None:  # noqa: ANN003
        self.logs.append(message)
        if extra.get("level") == "warn":
            self.warn_logs.append(message)

    def progress(self, **data) -> None:  # noqa: ANN003
        self.progress_events.append(data)

    async def checkpoint(self) -> None:
        await asyncio.sleep(0)


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture(autouse=True)
def _isolated_data_dir(data_dir, monkeypatch):
    monkeypatch.setenv("SALER_DATA_DIR", str(data_dir))
    return data_dir


@pytest.fixture()
def fake_mail() -> FakeMailSender:
    sender = FakeMailSender()
    registry.register(
        ProviderManifest(
            kind="mail",
            type_key="fake_mail_inline",
            display_name="假邮箱（内嵌图）",
            factory=lambda **kwargs: sender,
        )
    )
    return sender


@pytest.fixture()
def fake_sms() -> FakeSMSSender:
    sender = FakeSMSSender()
    registry.register(
        ProviderManifest(
            kind="sms",
            type_key="fake_sms_inline",
            display_name="假短信（内嵌图）",
            factory=lambda **kwargs: sender,
        )
    )
    return sender


def make_asset(db, data_dir, *, name="样品图.png", data=None, payload=b"image-bytes"):
    return asset_service.create_asset(
        db,
        filename=name,
        content_type="image/png",
        data=data if data is not None else png_bytes(payload),
        data_dir=data_dir,
    )


def make_channel(db, name, *, provider="fake_mail_inline", channel_type="email", **overrides):
    kwargs = {
        "channel_type": channel_type,
        "config": {"provider": provider},
        "identity": {"from_name": "Sales", "from_addr": f"{name}@example.com", "signature": "SIG"},
        "rate_per_minute": 6000,
        "daily_limit": 500,
    }
    kwargs.update(overrides)
    return channel_service.create_channel(db, name=name, **kwargs)


def make_company(db, name, *, email=None, phone=None, status="new") -> Company:
    company = Company(name=name, country="KE", language="en", status=status, source="crawl")
    db.add(company)
    db.commit()
    if email:
        db.add(
            Contact(
                company_id=company.id,
                type="email",
                value=email,
                value_normalized=email.lower(),
                category="procurement",
                is_primary=True,
            )
        )
    if phone:
        db.add(
            Contact(
                company_id=company.id,
                type="phone",
                value=phone,
                value_normalized=phone,
                category="procurement",
                is_primary=True,
            )
        )
    db.commit()
    return company


def make_theme(db, body_md: str, *, subject="Hi {{company_name}}", lang="en"):
    theme = content_service.create_theme(
        db, name=f"内嵌图主题-{body_md[:8]}", content_type="email", master_lang="zh"
    )
    variant = content_service.create_variant(
        db, theme_id=theme.id, lang=lang, subject=subject, body_md=body_md
    )
    content_service.set_status(db, variant.id, "published")
    return theme


def make_campaign(db, theme, channels, *, name="内嵌图计划"):
    from saler.core.campaigns import service as campaign_service

    return campaign_service.create_campaign(
        db,
        name=name,
        content_theme_id=theme.id,
        channel_ids=[channel.id for channel in channels],
        audience={"filters": {"status": ["new", "contacted"]}},
    )


async def run_round(session_factory, campaign_id, data_dir):
    from saler.core.sending.engine import run_campaign_round

    ctx = StubCtx()
    result = await run_campaign_round(
        ctx, session_factory, campaign_id, 1, sleep=_no_sleep, data_dir=data_dir
    )
    return result, ctx


class TestEngineInlineImages:
    @pytest.mark.asyncio
    async def test_engine_embeds_images_and_plain_text_keeps_alt(self, db, data_dir, session_factory, fake_mail):
        images = [
            make_asset(db, data_dir, name=f"样品{i}.png", payload=f"image-{i}".encode())
            for i in range(3)
        ]
        body = "Hello {{company_name}}\n" + "\n".join(
            f"![样品{i}](asset:{asset.id})" for i, asset in enumerate(images)
        )
        channel = make_channel(db, "主通道")
        make_company(db, "Acme", email="a@x.com")
        theme = make_theme(db, body)
        campaign = make_campaign(db, theme, [channel])
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["sent"] == 1, ctx.logs
        assert len(fake_mail.sent) == 1
        message = fake_mail.sent[0]
        assert "Hello Acme" in (message.body_text or "")
        assert "[图片: 样品0]" in (message.body_text or "")
        assert "[图片: 样品2]" in (message.body_text or "")
        assert "asset:" not in (message.body_text or "")
        assert len(message.inline_images) == 3
        assert [img.filename for img in message.inline_images] == [
            "样品0.png",
            "样品1.png",
            "样品2.png",
        ]
        assert all(img.content_type == "image/png" for img in message.inline_images)
        assert all(img.data.startswith(PNG_MAGIC) for img in message.inline_images)
        assert all(img.alt.startswith("样品") for img in message.inline_images)
        for img in message.inline_images:
            assert f'src="cid:{img.cid}"' in (message.body_html or "")
            assert f'alt="{img.alt}"' in (message.body_html or "")
        assert message.attachments == []

    @pytest.mark.asyncio
    async def test_total_size_over_3mib_fails_validation_without_smtp(
        self, db, data_dir, session_factory, fake_mail
    ):
        size = 800 * 1024  # 每张 < 1 MiB，4 张合计 3.125 MiB > 3 MiB
        images = [
            make_asset(db, data_dir, name=f"big{i}.png", data=png_of_size(size, bytes([65 + i])))
            for i in range(4)
        ]
        body = "\n".join(f"![大图{i}](asset:{asset.id})" for i, asset in enumerate(images))
        channel = make_channel(db, "超限通道")
        make_company(db, "Big Co", email="big@x.com")
        theme = make_theme(db, body)
        campaign = make_campaign(db, theme, [channel], name="超限计划")
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, _ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["failed"] == 1
        assert result["sent"] == 0
        assert fake_mail.sent == []
        db.expire_all()
        record = db.query(SendRecord).one()
        assert record.status == "failed"
        assert record.error_code == "validation"
        assert "3" in (record.error_message or "") and "MB" in (record.error_message or "")

    @pytest.mark.asyncio
    async def test_single_asset_over_1mib_fails_validation_without_smtp(
        self, db, data_dir, session_factory, fake_mail
    ):
        asset = make_asset(db, data_dir, name="giant.png")
        asset_service.asset_path(asset, data_dir).write_bytes(png_of_size(1024 * 1024 + 100))
        channel = make_channel(db, "单张超限通道")
        make_company(db, "Giant Co", email="giant@x.com")
        theme = make_theme(db, f"![巨图](asset:{asset.id})")
        campaign = make_campaign(db, theme, [channel], name="单张超限计划")
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, _ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["failed"] == 1
        assert fake_mail.sent == []
        db.expire_all()
        record = db.query(SendRecord).one()
        assert record.status == "failed"
        assert record.error_code == "validation"
        assert "1" in (record.error_message or "") and "MB" in (record.error_message or "")

    @pytest.mark.asyncio
    async def test_missing_asset_degrades_sends_and_logs_warning(
        self, db, data_dir, session_factory, fake_mail
    ):
        channel = make_channel(db, "缺图通道")
        make_company(db, "Missing Co", email="missing@x.com")
        theme = make_theme(db, "Hello {{company_name}}\n![缺失图](asset:999999)")
        campaign = make_campaign(db, theme, [channel], name="缺图计划")
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["sent"] == 1
        assert len(fake_mail.sent) == 1
        message = fake_mail.sent[0]
        assert message.inline_images == []
        assert "[图片: 缺失图]" in (message.body_text or "")
        assert "缺失图" in (message.body_html or "")
        assert "<img" not in (message.body_html or "")
        assert any("999999" in log for log in ctx.warn_logs)

    @pytest.mark.asyncio
    async def test_missing_file_degrades_sends_and_logs_warning(
        self, db, data_dir, session_factory, fake_mail
    ):
        asset = make_asset(db, data_dir, name="丢失文件.png")
        asset_service.asset_path(asset, data_dir).unlink()
        channel = make_channel(db, "丢文件通道")
        make_company(db, "File Co", email="file@x.com")
        theme = make_theme(db, f"![丢失文件](asset:{asset.id})")
        campaign = make_campaign(db, theme, [channel], name="丢文件计划")
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["sent"] == 1
        message = fake_mail.sent[0]
        assert message.inline_images == []
        assert "丢失文件" in (message.body_html or "")
        assert any(str(asset.id) in log for log in ctx.warn_logs)

    @pytest.mark.asyncio
    async def test_sms_channel_is_not_affected(self, db, data_dir, session_factory, fake_sms):
        channel = make_channel(db, "短信通道", provider="fake_sms_inline", channel_type="sms")
        make_company(db, "Sms Co", phone="+254700000001")
        theme = make_theme(db, "Hello {{company_name}}\n![图片说明](asset:999999)")
        campaign = make_campaign(db, theme, [channel], name="短信计划")
        from saler.core.campaigns import service as campaign_service

        campaign_service.start_round(db, campaign, round_no=1)

        result, _ctx = await run_round(session_factory, campaign.id, data_dir)
        assert result["sent"] == 1
        assert len(fake_sms.sent) == 1
        text = fake_sms.sent[0]["text"]
        assert "Hello Sms Co" in text
        assert "![图片说明](asset:999999)" in text


class TestTestSendWithImages:
    def test_channel_service_send_content_test_embeds_image(self, db, data_dir, fake_mail):
        asset = make_asset(db, data_dir, name="测试图.png", payload=b"test-send")
        channel = make_channel(db, "测试发送通道")
        outcome = channel_service.send_content_test(
            db,
            channel,
            to="me@example.com",
            subject="Test",
            body_text=f"Hello\n![测试图](asset:{asset.id})",
            body_md=f"Hello\n![测试图](asset:{asset.id})",
            data_dir=data_dir,
        )
        assert outcome["ok"] is True
        message = fake_mail.sent[0]
        assert len(message.inline_images) == 1
        assert message.inline_images[0].filename == "测试图.png"
        assert "Hello" in (message.body_text or "")
        assert "[图片: 测试图]" in (message.body_text or "")
        assert f'src="cid:{message.inline_images[0].cid}"' in (message.body_html or "")

    def test_channel_service_send_content_test_degrades_missing_asset(self, db, data_dir, fake_mail):
        channel = make_channel(db, "缺图测试通道")
        outcome = channel_service.send_content_test(
            db,
            channel,
            to="me@example.com",
            subject="Test",
            body_text="Hello\n![缺失](asset:888888)",
            body_md="Hello\n![缺失](asset:888888)",
            data_dir=data_dir,
        )
        assert outcome["ok"] is True
        message = fake_mail.sent[0]
        assert message.inline_images == []
        assert "缺失" in (message.body_html or "")
        assert "[图片: 缺失]" in (message.body_text or "")

    def test_channel_service_send_content_test_rejects_oversized_images(
        self, db, data_dir, fake_mail
    ):
        size = 800 * 1024
        images = [
            make_asset(db, data_dir, name=f"limit{i}.png", data=png_of_size(size, bytes([70 + i])))
            for i in range(4)
        ]
        body = "\n".join(f"![大{i}](asset:{asset.id})" for i, asset in enumerate(images))
        channel = make_channel(db, "超限测试通道")
        outcome = channel_service.send_content_test(
            db,
            channel,
            to="me@example.com",
            subject="Test",
            body_text=body,
            body_md=body,
            data_dir=data_dir,
        )
        assert outcome["ok"] is False
        assert "3" in outcome["detail"]
        assert fake_mail.sent == []

    def test_content_route_test_send_embeds_image(self, client, db, data_dir, fake_mail):
        upload = client.post(
            "/api/v1/content/assets",
            files={"file": ("样品.png", png_bytes(b"route"), "image/png")},
        )
        assert upload.status_code == 201, upload.text
        asset_id = upload.json()["id"]

        theme = client.post(
            "/api/v1/content/themes",
            json={"name": "路由测试主题", "content_type": "email", "master_lang": "zh"},
        ).json()
        variant = client.post(
            f"/api/v1/content/themes/{theme['id']}/variants",
            json={
                "lang": "zh",
                "subject": "Hi {{company_name}}",
                "body_md": f"Hello {{{{company_name}}}}\n![样品](asset:{asset_id})",
            },
        ).json()
        client.post(f"/api/v1/content/variants/{variant['id']}/publish")

        channel = client.post(
            "/api/v1/channels",
            json={
                "name": "路由测试通道",
                "channel_type": "email",
                "config": {"provider": "fake_mail_inline"},
                "identity": {"from_name": "Sales", "from_addr": "sales@example.com"},
            },
        ).json()

        resp = client.post(
            f"/api/v1/content/variants/{variant['id']}/test-send",
            json={
                "channel_id": channel["id"],
                "to": "me@example.com",
                "vars": {"company_name": "Acme"},
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True
        message = fake_mail.sent[-1]
        assert len(message.inline_images) == 1
        assert message.inline_images[0].filename == "样品.png"
        assert "Hello Acme" in (message.body_text or "")
        assert "[图片: 样品]" in (message.body_text or "")
        assert f'src="cid:{message.inline_images[0].cid}"' in (message.body_html or "")

    def test_campaign_route_test_send_embeds_image(self, client, db, data_dir, fake_mail):
        upload = client.post(
            "/api/v1/content/assets",
            files={"file": ("活动图.png", png_bytes(b"campaign"), "image/png")},
        )
        assert upload.status_code == 201, upload.text
        asset_id = upload.json()["id"]

        theme = client.post(
            "/api/v1/content/themes",
            json={"name": "活动测试主题", "content_type": "email", "master_lang": "zh"},
        ).json()
        variant = client.post(
            f"/api/v1/content/themes/{theme['id']}/variants",
            json={
                "lang": "en",
                "subject": "Hi {{company_name}}",
                "body_md": f"Hello {{{{company_name}}}}\n![活动图](asset:{asset_id})",
            },
        ).json()
        client.post(f"/api/v1/content/variants/{variant['id']}/publish")

        make_company(db, "Campaign Co", email="campaign@x.com")
        channel = client.post(
            "/api/v1/channels",
            json={
                "name": "活动测试通道",
                "channel_type": "email",
                "config": {"provider": "fake_mail_inline"},
                "identity": {"from_name": "Sales", "from_addr": "sales@example.com"},
            },
        ).json()
        campaign = client.post(
            "/api/v1/campaigns",
            json={
                "name": "活动测试计划",
                "content_theme_id": theme["id"],
                "channel_ids": [channel["id"]],
                "audience": {"filters": {"status": ["new", "contacted"]}},
            },
        ).json()

        resp = client.post(
            f"/api/v1/campaigns/{campaign['id']}/test-send",
            json={"n": 1, "to": "me@example.com"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ok"] is True, resp.text
        message = fake_mail.sent[-1]
        assert len(message.inline_images) == 1
        assert message.inline_images[0].filename == "活动图.png"
        assert "[图片: 活动图]" in (message.body_text or "")
