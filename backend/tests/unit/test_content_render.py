"""T091 单元测试：内容渲染（变量/告警）与语言匹配回退（FR-035/036/039）。"""

from __future__ import annotations

from saler.core.content.match import choose_variant
from saler.core.content.render import EmailBodyParts, parse_variables, render, render_email_body

# ---------- 渲染 ----------


def test_parse_variables_unique_and_ordered():
    text = "Hi {{company_name}}, {{ contact_name }} again {{company_name}}"
    assert parse_variables(text) == ["company_name", "contact_name"]


def test_render_replaces_and_warns_missing():
    rendered, warnings = render(
        "Hello {{company_name}}, buy from {{sender_name}} in {{country}}",
        {"company_name": "Acme", "sender_name": "Runte"},
    )
    assert rendered == "Hello Acme, buy from Runte in "
    assert len(warnings) == 1
    assert "country" in warnings[0]


def test_render_warns_unknown_variable():
    rendered, warnings = render("{{weird_token}} ok", {"company_name": "Acme"})
    assert rendered == " ok"
    assert any("weird_token" in w for w in warnings)


def test_render_no_variables_passthrough():
    rendered, warnings = render("plain text", {})
    assert rendered == "plain text"
    assert warnings == []


# ---------- 语言匹配 ----------


VARIANTS = {"en": "EN_CARD", "zh": "ZH_CARD"}


def test_auto_match_by_customer_language():
    card, lang, fallback = choose_variant(VARIANTS, customer_lang="en")
    assert (card, lang, fallback) == ("EN_CARD", "en", False)


def test_auto_fallback_marked_when_language_missing():
    card, lang, fallback = choose_variant(VARIANTS, customer_lang="ru", fallback_lang="en")
    assert (card, lang, fallback) == ("EN_CARD", "en", True)


def test_language_region_falls_back_to_main_code():
    card, lang, fallback = choose_variant(VARIANTS, customer_lang="zh-CN")
    assert (card, lang, fallback) == ("ZH_CARD", "zh", False)


def test_fixed_strategy_overrides_customer_language():
    card, lang, fallback = choose_variant(
        VARIANTS, customer_lang="ru", strategy="fixed", fixed_lang="zh"
    )
    assert (card, lang, fallback) == ("ZH_CARD", "zh", False)


def test_fixed_language_missing_uses_fallback():
    card, lang, fallback = choose_variant(
        VARIANTS, customer_lang="ru", strategy="fixed", fixed_lang="ar", fallback_lang="en"
    )
    assert (card, lang, fallback) == ("EN_CARD", "en", True)


def test_empty_variants_returns_none():
    assert choose_variant({}, customer_lang="en") == (None, None, False)


# ---------- 正文图片渲染（010-email-inline-images） ----------


class TestRenderEmailBody:
    def test_variables_and_inline_image_are_rendered(self):
        parts = render_email_body(
            "Hello {{company_name}}\n![样品图](asset:7)", {"company_name": "Acme"}
        )
        assert isinstance(parts, EmailBodyParts)
        assert parts.text == "Hello Acme\n[图片: 样品图]"
        assert "<br" in parts.html
        assert len(parts.images) == 1
        image = parts.images[0]
        assert image.asset_id == 7
        assert image.alt == "样品图"
        assert image.cid
        assert f'src="cid:{image.cid}"' in parts.html
        assert 'alt="样品图"' in parts.html
        assert parts.warnings == []

    def test_multiple_images_get_distinct_cids_and_duplicates_reuse_cid(self):
        parts = render_email_body("![a](asset:1)\n![b](asset:2)", {})
        assert [image.asset_id for image in parts.images] == [1, 2]
        assert len({image.cid for image in parts.images}) == 2
        assert parts.html.count("cid:") == 2

        duplicate = render_email_body("![a](asset:1)\n![again](asset:1)", {})
        assert len(duplicate.images) == 1
        assert duplicate.html.count("cid:") == 2
        assert duplicate.text.count("[图片:") == 2

    def test_html_escapes_body_and_alt(self):
        parts = render_email_body(
            'Hi <script>alert(1)</script> & {{x}}\n![<b>a</b>](asset:1)', {"x": '"q"'}
        )
        assert "<script" not in parts.html
        assert "&lt;script&gt;" in parts.html
        assert "&amp;" in parts.html
        assert "&quot;q&quot;" in parts.html
        assert 'alt="&lt;b&gt;a&lt;/b&gt;"' in parts.html

    def test_external_markdown_image_is_not_embedded(self):
        parts = render_email_body("![ext](https://example.com/a.png)", {})
        assert parts.images == []
        assert "<img" not in parts.html
        assert "![ext](https://example.com/a.png)" in parts.text
        assert "https://example.com/a.png" in parts.html

    def test_missing_asset_keeps_alt_text_and_warns(self):
        parts = render_email_body(
            "Hello\n![丢失图](asset:42)", {}, asset_exists=lambda asset_id: asset_id != 42
        )
        assert parts.images == []
        assert "<img" not in parts.html
        assert "丢失图" in parts.html
        assert "[图片: 丢失图]" in parts.text
        assert any("42" in warning for warning in parts.warnings)

    def test_variable_warnings_are_preserved(self):
        parts = render_email_body("{{missing_var}} ![a](asset:1)", {})
        assert any("missing_var" in warning for warning in parts.warnings)

    def test_preview_uses_asset_raw_url_and_escapes_alt_attribute(self):
        parts = render_email_body('![a"b](asset:3)', {}, preview=True)
        assert 'src="/api/v1/content/assets/3/raw"' in parts.html
        assert 'alt="a&quot;b"' in parts.html
        assert "cid:" not in parts.html
