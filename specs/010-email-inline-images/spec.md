# Feature Specification: 邮件支持内嵌图片与附件

**Feature Branch**: `010-email-inline-images`

**Created**: 2026-12-24

**Status**: Draft

**Input**: 销售需要在开发信正文中放置 3 张样品图（每张约 200–500 KB，单张不超过 1 MB），图片作为邮件正文的一部分内嵌（HTML + CID），客户无需点开附件即可看到；同时客户端默认不显示图片或只读纯文本时保留文字说明；保留普通附件能力兼容；总大小不宜过大（单封内嵌图片合计不超过 3 MiB）。

## User Scenarios & Testing *(mandatory)*

### User Story 1 - 在开发信正文插入样品图片并按 CID 内嵌发送 (Priority: P1)

销售在内容版本编辑器中上传 PNG/JPEG/GIF/WebP 样品图，编辑器在光标处插入 `![文件名](asset:ID)`，并展示该版本引用的图片缩略图与大小；预览区展示后端渲染的安全 HTML（图片通过素材接口预览）；正式发送或测试发送时，邮件 MIME 结构把图片以 `Content-ID`（`cid:`）内嵌在 HTML 正文中，客户无需点开附件即可直接看到图片。

**Why this priority**: 正文内嵌图片是本次需求的直接目标，且涉及素材存储、内容渲染、MIME 构造与发送引擎的端到端链路。

**Independent Test**: 通过 API 上传 1 张小图，写入正文引用后调用预览接口看到 `<img src="/api/v1/content/assets/{id}/raw">`；用假邮件适配器发送，断言 `OutgoingMail.inline_images` 携带图片且 `_build_message` 生成包含 `multipart/related`、`Content-ID`、`Content-Disposition: inline` 与 `cid:` 引用的 MIME。

**Acceptance Scenarios**:

1. **Given** 编辑器选中一张合法 PNG 图片，**When** 上传成功，**Then** 返回 `{id, filename, mime, size_bytes, sha256, url, markdown}`，正文光标处插入 `![文件名](asset:ID)`，预览显示缩略图与大小。
2. **Given** 正文包含 `![样品图](asset:1)` 且素材 1 存在，**When** 调用预览接口，**Then** 返回 `html` 含 `<img src="/api/v1/content/assets/1/raw" alt="样品图">`，同时保留 `subject`、`body`、`warnings` 字段。
3. **Given** 已发布内容正文引用素材 1，**When** 发送引擎发送邮件，**Then** `OutgoingMail` 含 `inline_images`（cid/data/content_type/filename/alt），HTML 使用 `cid:` 引用，SMTP 构造的 MIME 树 HTML 部分为 `multipart/related`，内嵌图带 `Content-ID` 与 `Content-Disposition: inline`。
4. **Given** 正文引用了多张图片，**When** 渲染与发送，**Then** 每张图片有稳定唯一的 CID，正文/纯文本与 HTML 内容一致。

---

### User Story 2 - 纯文本降级、普通附件兼容与异常保护 (Priority: P2)

客户端默认不显示图片或仅支持纯文本时，纯文本部分保留 `[图片: alt]` 文字说明；HTML 图片带 `alt`；同一批内嵌图也作为普通附件（`Content-Disposition: attachment`）随信附上（可通过通道配置 `attach_inline_images=false` 关闭）；普通文本内容与现有发送行为保持兼容；素材缺失/删除/文件丢失时降级发送并告警；单张或单封总大小超限时拒绝发送并给出可读错误；SMS 通道不受影响。

**Why this priority**: 兼容性、可访问性与尺寸/缺失保护决定功能能否安全上线，避免破坏既有发信与内容链路。

**Independent Test**: 直接检查 `_build_message` 的 MIME 树（纯文本 part 只含文字、内嵌图 inline、同一批图 attachment、其他附件独立挂载、无图片时结构不变）；在发送引擎与 test-send 中构造缺失素材、超限素材与纯文本内容，断言降级/失败行为。

**Acceptance Scenarios**:

1. **Given** 正文 `![样品图](asset:1)`，**When** 渲染纯文本版本，**Then** 文本含 `[图片: 样品图]`；HTML 图片带 `alt="样品图"` 且正文 HTML 转义。
2. **Given** 一封含内嵌图的 `OutgoingMail`，**When** 执行 `_build_message`，**Then** 纯文本 part 只含文字，HTML part 引用 `cid:`，内嵌图在 `multipart/related` 中为 inline，同一批图片也作为 attachment 附上；`attach_inline_images=false` 时不重复附上；无图片时 MIME 结构与旧实现一致。
3. **Given** 正文引用已删除或不存在的素材，**When** 发送或调用 test-send，**Then** 不崩溃、发送继续，保留 alt 文字并在 warnings/日志中告警。
4. **Given** 正文引用总大小超过 3 MiB 的图片，或读取到单张超过 1 MiB 的图片，**When** 发送引擎处理该记录，**Then** 该记录标记 failed（`error_code=validation`）并写明可读错误，不调用 SMTP。
5. **Given** SMS 通道与含 `![图片](asset:ID)` 的正文，**When** 发送，**Then** 仍按原有纯文本逻辑发送，不做素材解析。
6. **Given** 上传非法类型（含 SVG）、扩展名不匹配、魔数伪造或超过 1 MiB 的文件，**When** 调用上传接口，**Then** 返回 4xx 与可读中文错误；原始文件名含路径穿越时不会写到素材目录之外。

### Edge Cases

- 上传文件名包含 `../`、`..\`、引号、尖括号或控制字符：仅保存安全 basename，存储路径使用 `id + 白名单扩展名`；HTML 属性必须转义。
- 同名/同内容重复上传：允许新建素材记录，不要求去重。
- 正文引用外部 `http(s)` 图片：不联网抓取，不转内嵌，按普通文本保留。
- 同一素材被正文多次引用：复用 CID，只内嵌一份字节。
- 素材记录存在但磁盘文件丢失：视为缺失素材降级并告警。
- 预览返回的 `body` 兼容旧字段（变量渲染 + `[图片: alt]`），`warnings` 同时包含变量缺失与素材缺失告警。
- `DELETE /content/assets/{id}` 允许删除仍被内容引用的素材，后续发送按缺失素材降级。

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: 系统 MUST 新增 `content_asset` 表（`id`、`filename`、`mime`、`size_bytes`、`sha256`、`created_at`）并提供 Alembic 迁移。
- **FR-002**: 图片文件 MUST 存放在 `<resolve_data_dir()>/assets/email/` 下，文件名使用 `id + 安全扩展名`，不得信任原始文件名的路径；启动与上传时确保目录存在。
- **FR-003**: `POST /api/v1/content/assets` MUST 以 multipart 上传接受 `image/png`、`image/jpeg`、`image/gif`、`image/webp`，按 content-type 与扩展名双重校验并校验真实魔数；拒绝 SVG 与其他类型；单张 ≤ 1 MiB，超限返回 4xx 中文提示；返回 `{id, filename, mime, size_bytes, sha256, url, markdown}`。
- **FR-004**: `GET /api/v1/content/assets`、`GET /api/v1/content/assets/{id}`、`GET /api/v1/content/assets/{id}/raw`、`DELETE /api/v1/content/assets/{id}` MUST 可用；raw 带正确 media type 与 `Cache-Control`；不存在返回 404。
- **FR-005**: 正文 MUST 支持 Markdown 图片语法 `![alt](asset:ID)`；`core/content` 提供 `render_email_body(body_md, variables) -> EmailBodyParts(text, html, images, warnings)` 渲染辅助。
- **FR-006**: 渲染 MUST 先做变量替换，HTML 转义正文；将 `asset:` 图片转为 `<img src="cid:CID" alt="alt">` 并记录 `asset_id/cid/alt`；其他外链图片不抓取、不内嵌。
- **FR-007**: 纯文本版本 MUST 将图片引用保留为 `[图片: alt]` 文字说明；HTML 图片 MUST 带 `alt`。
- **FR-008**: 素材不存在/已删除/文件丢失时渲染与发送 MUST 不崩溃，保留 alt 文字并在 `warnings` 中告警，发送继续。
- **FR-009**: `POST /api/v1/content/variants/{id}/preview` MUST 增加 `html`（图片 `src` 指向 `/api/v1/content/assets/{id}/raw`）与 includes 缺失素材的 `warnings`，同时保留 `subject/body/warnings` 兼容字段。
- **FR-010**: `providers/mail/base.py` 的 `OutgoingMail` MUST 增加 `inline_images`（`cid/data/content_type/filename/alt`）与 `attachments`（`filename/data/content_type`），默认空列表，保持现有调用兼容。
- **FR-011**: SMTP `_build_message` MUST 在有内嵌图时构造纯文本 + HTML alternative 与 `multipart/related`（`Content-ID: <cid>`、`Content-Disposition: inline`），并将同一批图片作为 `Content-Disposition: attachment` 附上（通道配置 `attach_inline_images` 默认 true 可关闭）；其他附件独立挂载；无图片时保持原有结构。
- **FR-012**: 发送引擎 MUST 对 email 通道统一走渲染辅助解析素材，生成 `body_text/body_html/inline_images/attachments`；单封内嵌图片总字节 > 3 MiB 或单张 > 1 MiB 时该记录失败（`error_code=validation`）并写明可读错误，不能调用 SMTP；缺失素材降级发送并记录日志。
- **FR-013**: `channel_service.send_content_test` 与内容路由 test-send MUST 支持图片并复用同一渲染/素材解析逻辑，普通文本内容行为保持兼容。
- **FR-014**: SMS 通道 MUST 不受图片素材解析影响，保持原有发送文本行为。
- **FR-015**: 前端 `VariantEditor.vue` MUST 提供“插入图片”上传（multipart 调用素材接口），成功后光标处插入 `![文件名](asset:ID)`，展示该版本引用的图片缩略图与大小提示；预览区用后端返回的 `html` 经 `v-html` 渲染，并保留 subject 与 warnings 展示及变量示例值刷新。
- **FR-016**: 前端 API client MUST 支持 multipart 上传封装。

### Key Entities

- **ContentAsset**：图片素材元数据（`id`、`filename`、`mime`、`size_bytes`、`sha256`、`created_at`），文件实体位于数据目录 `assets/email/`。
- **EmailBodyParts / EmailBodyImage**：渲染结果（纯文本、HTML、内嵌图片引用列表、告警）。
- **InlineImage / OutgoingAttachment**：出信 MIME 中的内嵌图与普通附件值对象。

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 新增的资产存储/API、渲染、MIME、引擎与 test-send 单元测试全部通过；后端全量 `pytest tests/unit` 全绿。
- **SC-002**: 上传非法类型/伪造魔数/超过 1 MiB/路径穿越文件均被拒绝或安全隔离，返回可读中文错误。
- **SC-003**: 含 3 张 200–500 KB 图片的正文可正常渲染并发送，内嵌图片随 HTML 通过 CID 展示，纯文本保留 3 处 `[图片: alt]` 文字说明，普通附件能力不回归。
- **SC-004**: 总大小超过 3 MiB 的正文发送时记录失败为 `validation` 且不会调用 SMTP；缺失素材时发送成功并产生告警。
- **SC-005**: 前端 `pnpm build` 与相关 `pnpm test` 通过，编辑器可上传图片、插入 Markdown、显示缩略图/大小并渲染后端 HTML 预览。

## Assumptions

- 当前只有图片素材，普通附件的文章来源暂不在本 feature 的 UI 范围内，但 MIME 与 `OutgoingMail.attachments` 契约必须就绪并可用单元测试验证。
- 单张上限 1 MiB、单封内嵌合计上限 3 MiB 为产品硬约束；前端也按上传接口返回的错误提示用户。
- 现有内容变量渲染、版本管理、退订与发送限频机制保持不变。
- 预览 HTML 的图片地址由前端在请求时附加启动令牌查询参数，以兼容浏览器 `<img>` 无法携带自定义请求头的限制。
