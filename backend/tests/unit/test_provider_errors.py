"""T199 单元测试：错误分类新增 PARSE（网页端检索特有的解析失败）。"""

from __future__ import annotations

from saler.providers.errors import RETRYABLE_KINDS, ErrorKind, ProviderError


class TestParseKind:
    def test_parse_kind_value(self):
        assert ErrorKind.PARSE == "parse"

    def test_parse_not_retryable(self):
        assert ErrorKind.PARSE not in RETRYABLE_KINDS
        err = ProviderError(ErrorKind.PARSE, "结果容器存在但解析异常", provider="bing_html")
        assert err.retryable is False

    def test_str_kind_coerced_to_enum(self):
        err = ProviderError("parse", "条目结构不可读")
        assert err.kind is ErrorKind.PARSE


class TestInvalidRequestKind:
    """T304：请求不合法（400/413 等）必须与密钥/网络区分，且不可重试。"""

    def test_invalid_request_kind_value(self):
        assert ErrorKind.INVALID_REQUEST == "invalid_request"

    def test_invalid_request_not_retryable(self):
        assert ErrorKind.INVALID_REQUEST not in RETRYABLE_KINDS
        err = ProviderError(
            ErrorKind.INVALID_REQUEST, "查询超过 128 字符", provider="deepseek"
        )
        assert err.retryable is False

    def test_str_kind_coerced_to_enum(self):
        err = ProviderError("invalid_request", "请求体不合法")
        assert err.kind is ErrorKind.INVALID_REQUEST
