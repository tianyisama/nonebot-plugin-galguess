import nonebot
import pytest

nonebot.init(driver="~fastapi+~httpx", log_level="ERROR")
assert nonebot.load_plugin("nonebot_plugin_galguess")


@pytest.fixture
def storage_dirs(tmp_path, monkeypatch):
    import nonebot_plugin_localstore as localstore

    data, cache = tmp_path / "local-data", tmp_path / "local-cache"
    plugin_id = "nonebot_plugin_galguess"
    monkeypatch.setitem(localstore.plugin_config.localstore_plugin_data_dir, plugin_id, data)
    monkeypatch.setitem(localstore.plugin_config.localstore_plugin_cache_dir, plugin_id, cache)
    return data, cache
