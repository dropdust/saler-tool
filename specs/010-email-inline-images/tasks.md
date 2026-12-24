# Tasks: 邮件支持内嵌图片与附件

**Branch**: `010-email-inline-images` | **Spec**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md)

## Phase 1: 测试先行（红）

- [X] T364 [US1] 新增素材存储/API 测试 `backend/tests/unit/test_content_assets.py`：上传允许类型（PNG/JPEG/GIF/WebP）、同名/同内容重复新建、非法类型/SVG/扩展名不匹配/伪造魔数/超过 1 MiB 返回 4xx 中文提示、路径穿越文件名安全落盘；GET 元数据/list/raw（media_type 与 Cache-Control）/404、DELETE；preview 返回 `html`（raw URL）与缺失素材 warnings 且保留 subject/body/warnings per FR-001~004, FR-009
- [X] T365 [US1] 扩展 `backend/tests/unit/test_content_render.py`：`render_email_body` 变量渲染、HTML 转义、`![alt](asset:ID)` → `cid:` img 与图片记录、纯文本 `[图片: alt]`、外链图片不内嵌、缺失素材降级告警、`preview=True` raw URL 与 alt 属性转义 per FR-005~008
- [X] T366 [US2] 扩展 `backend/tests/unit/test_mail_adapter.py`：`_build_message` 的 MIME 树（plain 仅文字、HTML alternative、multipart/related + `Content-ID: <cid>` + inline、同一批图 attachment、其他附件、`attach_inline_images=false`、无图片结构不变）per FR-010~011
- [X] T367 [US2] 新增 `backend/tests/unit/test_sending_inline_images.py`：假邮件适配器下引擎传递 `inline_images` 与合理 body_text/body_html；总大小 > 3 MiB / 单张 > 1 MiB 记录 failed（validation）且不调用 SMTP；缺图/文件丢失降级发送并告警；SMS 通道不受影响；content test-send 与 campaign test-send 支持图片 per FR-012~014

## Phase 2: 后端实现（绿）

- [X] T368 [US1] 新增 `ContentAsset` 模型与 Alembic 迁移（autogenerate），实现 `backend/src/saler/core/content/assets.py`（类型/扩展名/魔数/大小校验、安全文件名、目录确保、CRUD/读取），并在 `services/datadir.py` 布局加入 `assets/email` per FR-001~002
- [X] T369 [US1] 新增素材 API 路由（`backend/src/saler/api/routes/content.py`：`GET/POST /content/assets`、`GET /content/assets/{id}`、`GET .../raw`、`DELETE`），更新 preview 返回 `html` + 缺失素材 warnings；test-send 传递 `body_md`/`data_dir` per FR-003~004, FR-009, FR-013
- [X] T370 [US1] 在 `backend/src/saler/core/content/render.py` 实现 `render_email_body`/`EmailBodyParts`/`EmailBodyImage`/`image_cid`，新增 `backend/src/saler/core/content/email_content.py` 的 `prepare_email_content`（素材解析、缺失降级告警、3 MiB 总量与 1 MiB 单张校验）per FR-005~008, FR-012
- [X] T371 [US2] 扩展 `providers/mail/base.py`（`InlineImage`/`Attachment` 与 `OutgoingMail` 字段）和 `providers/mail/smtp.py`（`_build_message` 的 related/CID/inline、附件副本、`attach_inline_images` 配置），保持无图片结构不变 per FR-010~011
- [X] T372 [US1/US2] 接入 `core/sending/engine.py` 与 `core/sending/channel_service.py`：email 发送/试发统一走渲染与素材解析，超限记录 failed(validation) 不调用 SMTP，缺图降级并记录日志，SMS 不变；路由传递 `data_dir` per FR-012~014

## Phase 3: 前端

- [X] T373 [US1] 更新 `frontend/src/api/client.ts`（multipart `upload`）、`frontend/src/api/types.ts`（`ContentAssetRow`/preview `html`）、`frontend/src/views/content/VariantEditor.vue`（插入图片上传与光标插入、素材缩略图/大小提示、v-html 预览 html 与 warnings、变量示例刷新）；新增 `frontend/tests/variant-editor-images.test.ts` 并运行前端测试 per FR-015~016

## Phase 4: 验证与收口

- [X] T374 验证：`cd backend && .venv/bin/python -m pytest tests/unit -q` 全绿；相关 contract/integration 回归；`cd frontend && pnpm test && pnpm build` 通过；Alembic 临时库 upgrade/downgrade；勾选 tasks 并提交 per SC-001~SC-005
