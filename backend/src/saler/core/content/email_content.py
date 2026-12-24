"""邮件正文发送前准备（010-email-inline-images）：素材解析 + 渲染 + 尺寸上限。

发送引擎、内容测试发送与预览共用同一套素材解析与渲染逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from sqlalchemy.orm import Session

from saler.core.content.assets import MAX_ASSET_BYTES, AssetMissing, load_asset
from saler.core.content.render import find_asset_images, render, render_email_body
from saler.core.errors import ValidationFailed
from saler.db.models import ContentAsset
from saler.providers.mail.base import Attachment, InlineImage

#: 单封邮件内嵌图片总字节上限（3 MiB）
MAX_INLINE_TOTAL_BYTES = 3 * 1024 * 1024


@dataclass
class PreparedEmail:
    body_text: str
    body_html: str
    inline_images: list[InlineImage] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def prepare_email_content(
    db: Session,
    body_md: str,
    *,
    variables: dict[str, str | None] | None = None,
    data_dir: Path | str | None = None,
) -> PreparedEmail:
    """读取正文引用的素材并生成 OutgoingMail 所需正文/内嵌图。

    - 素材缺失/已删除/文件丢失：降级为文字说明并记录日志/告警；
    - 单张 > 1 MiB 或去重后合计 > 3 MiB：抛 ``ValidationFailed``（不发送）。
    """
    rendered, _ = render(body_md or "", variables or {})
    loaded: dict[int, tuple[ContentAsset, bytes]] = {}
    total_bytes = 0
    for asset_id, _alt in find_asset_images(rendered):
        try:
            row, data = load_asset(db, asset_id, data_dir=data_dir)
        except AssetMissing as exc:
            logger.warning("邮件内嵌图片缺失（asset_id={}）：{}", asset_id, exc)
            continue
        if len(data) > MAX_ASSET_BYTES:
            raise ValidationFailed(
                f"图片「{row.filename}」大小超过单张 1 MB 上限"
                f"（{len(data) / 1024 / 1024:.2f} MB）"
            )
        total_bytes += len(data)
        if total_bytes > MAX_INLINE_TOTAL_BYTES:
            raise ValidationFailed(
                f"单封内嵌图片总大小超过 3 MB 上限"
                f"（当前 {total_bytes / 1024 / 1024:.2f} MB），请减少或压缩图片"
            )
        loaded[asset_id] = (row, data)

    parts = render_email_body(
        body_md,
        variables or {},
        asset_exists=lambda asset_id: asset_id in loaded,
    )
    inline_images: list[InlineImage] = []
    for image in parts.images:
        row, data = loaded[image.asset_id]
        inline_images.append(
            InlineImage(
                cid=image.cid,
                data=data,
                content_type=row.mime,
                filename=row.filename,
                alt=image.alt or row.filename,
            )
        )
    return PreparedEmail(
        body_text=parts.text,
        body_html=parts.html,
        inline_images=inline_images,
        attachments=[],
        warnings=list(parts.warnings),
    )
