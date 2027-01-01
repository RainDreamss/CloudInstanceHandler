# tests/hwyun/conftest.py
"""华为云 mock 层公共夹具：假凭证 + 零网络假客户端注入。"""
import pytest


@pytest.fixture
def install_fake_client(monkeypatch):
    """把目标模块用于建客户端的 SDK 客户端类临时替换为返回假 client 的工厂。

    用法：install_fake_client(module, "EcsClient", fake_client)
         install_fake_client(module, "hwvpcv2.VpcClient", fake_client)
    """
    def _install(module, attr_name, client):
        owner = module
        parts = attr_name.split(".")
        for part in parts[:-1]:
            owner = getattr(owner, part)

        class _Builder:
            def with_credentials(self, *args, **kwargs):
                return self

            def with_region(self, *args, **kwargs):
                return self

            def build(self):
                return client

        class _ClientFactory:
            @staticmethod
            def new_builder():
                return _Builder()

        monkeypatch.setattr(owner, parts[-1], _ClientFactory)
    return _install
