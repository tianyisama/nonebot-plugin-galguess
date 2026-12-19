"""猜 GalGame 角色。题库维护命令也可以在未初始化 NoneBot 时导入子包。"""

from nonebot import require
from nonebot.plugin import PluginMetadata, get_plugin_by_module_name, inherit_supported_adapters

if get_plugin_by_module_name(__name__) is not None:
    require("nonebot_plugin_alconna")
    require("nonebot_plugin_waiter")
    require("nonebot_plugin_localstore")

    from . import runtime as runtime
    from .config import Config

    __plugin_meta__ = PluginMetadata(
        name="猜 GalGame 角色",
        description="选择会社后，从本地 VNDB/Bangumi 题库进行多人抢答",
        usage="/猜角色 或 /猜小众角色 查看会社；也可直接发送 /猜角色ID、/猜角色会社名。",
        homepage="https://github.com/tianyisama/nonebot-plugin-galguess",
        type="application",
        config=Config,
        supported_adapters=inherit_supported_adapters("nonebot_plugin_alconna"),
    )
