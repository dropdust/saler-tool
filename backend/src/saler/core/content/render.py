"""内容变量渲染（contracts/data-exchange.md §5；FR-035/039）。

语法 ``{{variable_name}}``；未知/缺值变量渲染为空并在预览中告警（不阻断发布，由人决定）。
"""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field

VARIABLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
#: 正文图片引用：仅匹配本地素材 ``![alt](asset:ID)``；外链图片不内嵌。
ASSET_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\(\s*asset:(?P<id>\d+)\s*\)")

BUILTIN_VARIABLES = (
    "company_name",
    "contact_name",
    "country",
    "language",
    "sender_name",
    "signature",
    "today",
)


def parse_variables(text: str) -> list[str]:
    """按出现顺序返回去重的小写变量名。"""
    found: list[str] = []
    for match in VARIABLE_RE.finditer(text or ""):
        name = match.group(1).lower()
        if name not in found:
            found.append(name)
    return found


def render(template: str, variables: dict[str, str | None]) -> tuple[str, list[str]]:
    """返回 (渲染结果, 告警列表)；缺失/未知变量渲染为空并告警。"""
    warnings: list[str] = []

    def _substitute(match: re.Match) -> str:
        name = match.group(1).lower()
        value = variables.get(name)
        if value in (None, ""):
            warnings.append(f"变量 {{{{{name}}}}} 缺失，已渲染为空")
            return ""
        return str(value)

    return VARIABLE_RE.sub(_substitute, template or ""), warnings


@dataclass(frozen=True)
class EmailBodyImage:
    """渲染后的正文内嵌图片引用。"""

    asset_id: int
    cid: str
    alt: str


@dataclass
class EmailBodyParts:
    """邮件正文渲染结果：纯文本、HTML、内嵌图片与告警。"""

    text: str
    html: str
    images: list[EmailBodyImage] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def image_cid(asset_id: int) -> str:
    """稳定且同一素材复用的 Content-ID（不含尖括号）。"""
    return f"asset-{asset_id}@saler.local"


def find_asset_images(text: str) -> list[tuple[int, str]]:
    """按出现顺序返回去重的 (asset_id, alt)，供发送前读取素材。"""
    found: list[tuple[int, str]] = []
    seen: set[int] = set()
    for match in ASSET_IMAGE_RE.finditer(text or ""):
        asset_id = int(match.group("id"))
        if asset_id in seen:
            continue
        seen.add(asset_id)
        found.append((asset_id, (match.group("alt") or "").strip()))
    return found


def _escape_html_text(text: str) -> str:
    escaped = html_lib.escape(text, quote=True)
    return escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def render_email_body(
    body_md: str,
    variables: dict[str, str | None] | None = None,
    *,
    asset_exists=None,
    preview: bool = False,
) -> EmailBodyParts:
    """渲染邮件正文：变量替换 → HTML 转义 → ``asset:`` 图片转 CID/预览 img。

    - 纯文本保留 ``[图片: alt]`` 文字说明；
    - ``preview=True`` 时 HTML img 指向素材 raw URL（供前端预览），否则使用 ``cid:``；
    - ``asset_exists`` 返回 False 时不生成 img，保留 alt 文字并在 warnings 告警；
    - 其他 Markdown 图片（外链）按普通文本保留，不联网抓取。
    """
    rendered, warnings = render(body_md or "", variables or {})

    text = ASSET_IMAGE_RE.sub(
        lambda match: "[图片: "
        + ((match.group("alt") or "").strip() or f"图片{int(match.group('id'))}")
        + "]",
        rendered,
    )

    chunks: list[str] = []
    images: list[EmailBodyImage] = []
    seen_images: set[int] = set()
    cursor = 0
    for match in ASSET_IMAGE_RE.finditer(rendered):
        chunks.append(_escape_html_text(rendered[cursor : match.start()]))
        asset_id = int(match.group("id"))
        alt = (match.group("alt") or "").strip() or f"图片{asset_id}"
        available = True if asset_exists is None else bool(asset_exists(asset_id))
        if available:
            cid = image_cid(asset_id)
            if asset_id not in seen_images:
                seen_images.add(asset_id)
                images.append(EmailBodyImage(asset_id=asset_id, cid=cid, alt=alt))
            src = f"/api/v1/content/assets/{asset_id}/raw" if preview else f"cid:{cid}"
            safe_src = html_lib.escape(src, quote=True)
            safe_alt = html_lib.escape(alt, quote=True)
            chunks.append(f'<img src="{safe_src}" alt="{safe_alt}">')
        else:
            chunks.append(html_lib.escape(f"[图片: {alt}]", quote=True))
            warnings.append(
                f"图片素材 #{asset_id} 不存在或已删除，已保留文字说明：[图片: {alt}]"
            )
        cursor = match.end()
    chunks.append(_escape_html_text(rendered[cursor:]))
    html = f"<p>{''.join(chunks)}</p>"
    return EmailBodyParts(text=text, html=html, images=images, warnings=warnings)
