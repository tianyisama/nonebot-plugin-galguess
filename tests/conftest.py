import nonebot

nonebot.init(driver="~fastapi+~httpx", log_level="ERROR")
assert nonebot.load_plugin("nonebot_plugin_galguess")
