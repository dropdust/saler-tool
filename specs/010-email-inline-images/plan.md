# Implementation Plan: 邮件支持内嵌图片与附件

**Branch**: `010-email-inline-images` | **Date**: 2026-12-24 | **Spec**: [spec.md](./spec.md)

## Summary

新增图片素材表与本地文件存储（`assets/email/`）及 `/api/v1/content/assets` API；在 `core/content` 增加 `render_email_body` 与 `prepare_email_content`，把正文中的 `![alt](asset:ID)` 渲染为纯文本 `[图片: alt]` 与 HTML（发送用 `cid:`、预览用素材 raw URL），并做变量替换、HTML 转义、缺失素材告警与尺寸校验；扩展 `OutgoingMail` 支持内嵌图与普通附件，SMTP `_build_message` 生成 `multipart/related` + CID 内嵌与附件副本；发送引擎、`channel_service.send_content_test` 与内容路由 test-send 统一走渲染/素材解析；前端编辑器支持 multipart 上传、光标插入 Markdown、缩略图/大小提示与后端 HTML 预览。

## Technical Context

**Language/Version**: Python 3.12+ / TypeScript 5.x + Vue 3

**Primary Dependencies**: FastAPI、SQLAlchemy 2、Alembic、aiosmtplib、python-multipart（新增，用于 multipart 上传）、Element Plus、Vitest/Vite

**Storage**: SQLite（`content_asset` 表）+ 本地数据目录文件 `<resolve_data_dir()>/assets/email/<id>.<ext>`

**Testing**: pytest（单元/契约/集成，临时数据目录）、Vitest

**Target Platform**: 本地桌面应用（Linux/macOS/Windows）与本地 API

**Performance Goals**: 上传单张 ≤ 1 MiB、单封内嵌合计 ≤ 3 MiB；渲染为线性扫描

**Constraints**: 不联网抓取外链图片；不修改现有内容版本/发送限频/退订逻辑；所有测试使用临时数据目录，禁止触碰 `~/.local/share/saler-tool/saler.db`

**Scale/Scope**: 单用户桌面工具；每个内容版本通常引用 1–3 张样品图

## Technical Approach

### 1. 数据与存储

- `backend/src/saler/db/models/content.py` 新增 `ContentAsset`（`content_asset`：`id` / `filename` / `mime` / `size_bytes` / `sha256` / `created_at`），在 `db/models/__init__.py` 注册。
- 用 Alembic autogenerate 生成迁移（基于 `9c1e5b7a2d34`），仅包含 `content_asset` 表。
- `backend/src/saler/core/content/assets.py`：
  - `MAX_ASSET_BYTES = 1 MiB`；允许 `image/png(.png)`、`image/jpeg(.jpg/.jpeg)`、`image/gif(.gif)`、`image/webp(.webp)`。
  - 文件名 `sanitize_filename` 取 basename、剔除控制字符；存储路径只使用 `id + 白名单扩展名`。
  - 魔数检测 PNG/JPEG/GIF/WebP，且必须与声明 MIME 一致。
  - `create_asset` / `get_asset` / `list_assets` / `load_asset` / `asset_exists` / `delete_asset`；`asset_dir(data_dir)` 默认使用 `resolve_data_dir()`。
  - `services/datadir.py` 的 `_SUBDIRS` 增加 `assets/email`，启动 `ensure_layout` 即创建。

### 2. 渲染辅助

- `backend/src/saler/core/content/render.py`：
  - `ASSET_IMAGE_RE = !\[(?P<alt>[^\]]*)\]\(asset:(?P<id>\d+)\)`；`ASSET_IMAGE_URL_RE` 只匹配 `asset:`，不处理外链图片。
  - `image_cid(asset_id)` 返回稳定 CID（如 `asset-{id}@saler.local`），同一素材复用同一 CID。
  - `EmailBodyImage(asset_id, cid, alt)`、`EmailBodyParts(text, html, images, warnings)`。
  - `render_email_body(body_md, variables=None, *, asset_exists=None, preview=False)`：
    1. 调 `render()` 做变量替换并保留变量告警；
    2. 纯文本把每个图片引用替换为 `[图片: alt]`（alt 为空时回退素材编号）；外链图片原样保留；
    3. HTML 对文本片段 `html.escape(quote=True)` 并换行转 `<br/>`；可用图片生成 `<img src="cid:..." alt="...">`（`preview=True` 时 `src="/api/v1/content/assets/{id}/raw"`）；`asset_exists` 返回 False 时不生成 img，保留 alt 文字并追加缺失告警；
    4. `images` 去重记录 `asset_id/cid/alt`。
- `backend/src/saler/core/content/email_content.py`：
  - `MAX_INLINE_TOTAL_BYTES = 3 MiB`、`PreparedEmail(body_text, body_html, inline_images, attachments, warnings)`。
  - `prepare_email_content(db, body_md, *, variables=None, data_dir=None)`：先变量渲染得到素材引用 id，逐个 `load_asset`；缺失→记录告警并降级；单张 > 1 MiB 或去重后总字节 > 3 MiB → 抛 `ValidationFailed`（含中文上限提示）；可用素材组成 `InlineImage`，调用 `render_email_body` 输出 HTML/纯文本。
- 预览接口：使用 `request.app.state.data_dir` 检查 `asset_exists`，返回 `{subject, body, html, warnings}`，缺失素材进入 warnings。

### 3. MIME 与发送

- `providers/mail/base.py`：新增 `InlineImage(cid, data, content_type, filename, alt="")` 与 `Attachment(filename, data, content_type="application/octet-stream")`；`OutgoingMail` 增加默认空列表的 `inline_images` / `attachments`。
- `providers/mail/smtp.py`：
  - `SmtpMailSender` 增加 `attach_inline_images: bool = True`（工厂从 `config["attach_inline_images"]` 读取，MANIFEST 暴露布尔配置）。
  - `_build_message`：
    - 无内嵌图：沿用旧逻辑（纯 HTML 或 text+alternative），有普通附件时 `make_mixed()` 后 `add_attachment`。
    - 有内嵌图：`text/plain` + `add_alternative(html)`，对 HTML part 调 `add_related(..., cid="<cid>", disposition="inline", filename=...)`；若 `attach_inline_images` 或存在其他附件则 `make_mixed()` 并把同一批图片以 `add_attachment` 附上，再加普通附件。确保 plain part 只含纯文本。
- `core/sending/engine.py`：
  - email 通道发送前调用 `prepare_email_content(db, body, data_dir=data_dir)`，日志记录缺失素材告警；`ValidationFailed`（尺寸超限）→ 记录 `failed` + `error_code="validation"` + 可读错误，`continue` 不调用 SMTP。
  - `_build_send_call` 使用 `PreparedEmail` 构造 `OutgoingMail`；SMS 分支保持原逻辑。
  - `run_campaign_round` / `test_send` 增加可选 `data_dir` 参数，路由传入 `request.app.state.data_dir`。
- `core/sending/channel_service.py`：`send_content_test` 增加 `body_md` / `inline_images` / `attachments` / `data_dir` 可选参数；email 且提供 `body_md` 时调用 `prepare_email_content`（尺寸失败返回 `{ok: False, detail}`）；旧 `body_text`/`body_html` 调用兼容。内容路由与 campaign test-send 传入渲染后的 `body_md`，并同步覆盖 `api/routes/content.py` 的 preview/test-send。
- 发送引擎 `run_campaign_round` 与 `test_send`、内容路由 test-send、campaign 路由均传递 `data_dir`，保证隔离与迁移后位置正确。

### 4. 前端

- `frontend/src/api/client.ts`：新增 multipart 上传封装 `api.upload(path, formData)`（不手动设置 Content-Type，带 `X-App-Token`，复用统一错误包解析）。
- `frontend/src/api/types.ts`：新增 `ContentAssetRow`，`ContentPreview` 类型增加 `html`。
- `frontend/src/views/content/VariantEditor.vue`：
  - 正文编辑区增加“插入图片”按钮与隐藏 `<input type="file" accept="image/png,image/jpeg,image/gif,image/webp">`；选择后 `FormData` 上传，成功后在光标处插入服务端返回的 `![文件名](asset:ID)` 并刷新素材列表/预览。
  - 解析正文中的 `asset:ID`，展示对应素材缩略图、文件名、大小（KB/MB）与缺失提示；`<img>` 地址附加启动令牌查询参数。
  - 预览区使用后端 `html` 经 `v-html` 渲染（仅后端转义内容），保留 subject、warnings 与变量示例值刷新；`body` 字段仍作为无 html 时的降级展示。
- 新增前端测试 `frontend/tests/variant-editor-images.test.ts`：验证预览 HTML 渲染、素材缩略图/大小、上传后插入 Markdown。

## Project Structure

```text
backend/
├── alembic/versions/                 # 新增 content_asset 迁移
├── src/saler/
│   ├── api/
│   │   ├── main.py                   # 启动确保素材目录（可选）+ 路由注册
│   │   └── routes/
│   │       ├── content.py            # 素材 API、preview html、test-send
│   │       └── campaigns.py          # 传递 data_dir
│   ├── core/
│   │   ├── content/
│   │   │   ├── assets.py             # 素材存储与校验
│   │   │   ├── email_content.py      # 素材解析与 PreparedEmail
│   │   │   └── render.py             # render_email_body
│   │   └── sending/
│   │       ├── channel_service.py    # send_content_test 支持图片
│   │       └── engine.py             # 渲染/素材解析/尺寸校验/缺图降级
│   ├── db/models/content.py          # ContentAsset
│   ├── providers/mail/{base.py,smtp.py}
│   └── services/datadir.py           # assets/email 布局
└── tests/
    ├── unit/test_content_assets.py
    ├── unit/test_content_render.py
    ├── unit/test_mail_adapter.py
    └── unit/test_sending_inline_images.py

frontend/
├── src/api/{client.ts,types.ts}
├── src/views/content/VariantEditor.vue
└── tests/variant-editor-images.test.ts
```

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| 新增第三方依赖 `python-multipart` | FastAPI 解析 multipart 上传（`UploadFile`/`FormData`）的标准必需依赖 | 手写 multipart 解析器易出错且非 FastAPI 惯例；该依赖轻量、维护活跃 |
| 前端在预览 HTML 的素材 URL 附加 `token` 查询参数 | 浏览器 `<img>` 无法携带 `X-App-Token` 请求头，现有中间件支持查询参数令牌 | 放宽素材接口鉴权会破坏本地 API 统一认证边界 |

## Verification

1. 测试先行：先新增/扩展 T364–T367 的单元/契约测试并确认失败，再实现 T368–T372。
2. `cd backend && .venv/bin/python -m pytest tests/unit -q` 全绿；并运行相关契约/集成测试确认回归（特别是 content/campaign/channel）。
3. 前端 `cd frontend && pnpm test && pnpm build` 通过。
4. Alembic 迁移在临时库上 `upgrade head`/`downgrade` 验证。
