"""桌面/--server 入口的数据目录接线（T244 验收补正）。

缺陷背景：``_build_app(data_dir)`` 调用 ``create_app`` 时漏传 ``data_dir``，
``app.state.data_dir`` 恒为 None；备份/恢复/导出/回灌等按 ``Path.cwd()``
解析数据目录，真实运行时找不到 ``saler.db``（备份直接 422/失败）。
"""

from __future__ import annotations

from pathlib import Path


def test_build_app_passes_data_dir_to_create_app(monkeypatch, tmp_path: Path) -> None:
    from saler.desktop import app as desktop

    captured: dict = {}

    def fake_create_app(**kwargs):
        captured.update(kwargs)
        return object()

    class FakeToken:
        def __init__(self, value: str | None = None) -> None:
            self.value = "test-token"

    monkeypatch.setattr("saler.api.main.create_app", fake_create_app)
    monkeypatch.setattr("saler.services.datadir.check_writable", lambda _p: (True, ""))
    monkeypatch.setattr("saler.security.crypto.resolve_secret_box", lambda _p: None)
    monkeypatch.setattr("saler.services.migrations.run_migrations", lambda _url: None)
    monkeypatch.setattr("saler.jobs.maintenance.run_maintenance", lambda _db: None)
    monkeypatch.setattr("saler.security.token.AppToken", FakeToken)
    monkeypatch.setattr(desktop, "_frontend_dist", lambda: tmp_path)

    desktop._build_app(tmp_path)

    assert captured["data_dir"] == tmp_path
