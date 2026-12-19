"""QQ 原生 Markdown、指令键盘及本插件拥有的图片素材。"""

import asyncio
import hashlib
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.drivers import Request
from nonebot_plugin_localstore import get_plugin_cache_dir, get_plugin_data_dir
from PIL import Image

from .galguess_data.companies import Mode, atomic_json


def button(
    label: str,
    text: str = "/",
    *,
    enter: bool = False,
    url: str | None = None,
) -> dict:
    action = {
        "type": 0 if url is not None else 2,
        "permission": {"type": 2},
        "data": url if url is not None else text,
        "unsupport_tips": "请手动打开链接" if url is not None else "请手动输入指令",
    }
    if url is None:
        action["enter"] = enter
    return {
        "id": uuid4().hex,
        "render_data": {"label": label, "visited_label": label, "style": 1},
        "action": action,
    }


def keyboard(label: str) -> dict:
    return {"content": {"rows": [{"buttons": [button(label)]}]}}


def ending_keyboard(mode: Mode, company_number: int, work_id: str) -> dict:
    current = "/猜角色" if mode == "normal" else "/猜小众角色"
    other = "/猜小众角色" if mode == "normal" else "/猜角色"
    return {
        "content": {
            "rows": [
                {
                    "buttons": [
                        button("再来一次", f"{current}{company_number}", enter=True),
                        button("查看作品详情", url=f"https://vndb.org/{work_id}"),
                    ]
                },
                {"buttons": [button("猜其他会社", current), button(other[1:], other)]},
            ]
        }
    }


def escape(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#+.!|~-])", r"\\\1", text)


async def api(bot: Bot, method: str, path: str, payload: dict | None = None):
    # 复用适配器的 API 域名、鉴权与令牌刷新；素材接口尚未在 QQ 适配器中封装。
    request = Request(method, bot.adapter.get_api_base().joinpath(path), json=payload)
    return await bot._request(request)


async def put_image(url: str, data: bytes, content_type: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("QQ 素材接口返回了无效的上传地址")
    # 预签名 PUT 使用独立客户端，避免把机器人鉴权头或 Cookie 发往对象存储。
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        response = await client.put(url, content=data, headers={"Content-Type": content_type})
        response.raise_for_status()
        return response.headers.get("ETag", "").strip('"').lower()


class Materials:
    def __init__(self, data_dir: Path, cache_dir: Path, bot_id: str):
        name = f"{hashlib.sha256(bot_id.encode()).hexdigest()}.json"
        self.path = cache_dir / "qq-materials" / name
        self.cleanup_path = data_dir / "qq-cleanup" / name
        self.lock = asyncio.Lock()
        self.cached: dict[str, dict] = {}
        self.pending: list[str] = []
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            self.cached = state.get("menus", {})
        except (OSError, ValueError, TypeError):
            pass
        # 删除重试队列必须在本地菜单缓存被清理后仍可恢复。
        if self.cleanup_path.is_file():
            self.pending = json.loads(self.cleanup_path.read_text(encoding="utf-8"))["cleanup"]

    def save_menus(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(self.path, {"menus": self.cached})

    def save_pending(self) -> None:
        if self.pending:
            self.cleanup_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.cleanup_path, {"cleanup": self.pending})
        else:
            self.cleanup_path.unlink(missing_ok=True)

    async def clean(self, bot: Bot) -> None:
        for image_id in tuple(self.pending):
            try:
                await api(bot, "DELETE", f"v2/media-images/{quote(image_id, safe='')}/delete")
            except Exception as exc:
                # 保留失败的删除记录，下次发送前重试；不输出 URL、鉴权或完整响应。
                logger.warning(f"猜角色临时素材清理待重试：{type(exc).__name__}")
            else:
                self.pending.remove(image_id)
                self.save_pending()

    async def upload(self, bot: Bot, data: bytes, *, menu: bool) -> tuple[str, str, bool]:
        digest = hashlib.sha256(data).hexdigest()
        cached = self.cached.get(digest) if menu else None
        if cached and cached.get("expires_at", 0) > time.time() + 3600:
            return cached["image_id"], cached["url"], True
        if cached:
            self.pending.append(cached["image_id"])
            del self.cached[digest]
            self.save_pending()
            self.save_menus()
            await self.clean(bot)
        with Image.open(io.BytesIO(data)) as image:
            image_format = image.format
        formats = {
            "JPEG": ("jpg", "image/jpeg"),
            "PNG": ("png", "image/png"),
            "WEBP": ("webp", "image/webp"),
            "GIF": ("gif", "image/gif"),
        }
        if image_format not in formats or len(data) > 10 * 1024 * 1024:
            raise ValueError("QQ Markdown 素材要求图片不超过 10 MiB")
        extension, content_type = formats[image_format]
        md5 = hashlib.md5(data).hexdigest()
        prepared = await api(
            bot,
            "POST",
            "v2/media-images/prepare",
            {
                "file_name": f"galguess-{uuid4().hex}.{extension}",
                "file_size": len(data),
                "content_type": content_type,
                "md5": md5,
                "sha1": hashlib.sha1(data).hexdigest(),
            },
        )
        etag = await put_image(prepared["presigned_url"], data, content_type)
        if etag != md5:
            raise ValueError("QQ 图片上传后的 ETag 与本地 MD5 不一致")
        material = await api(
            bot,
            "POST",
            "v2/media-images/complete",
            {
                "upload_id": prepared["upload_id"],
                "md5": etag,
            },
        )
        image_id, url = str(material["image_id"]), material["url"]
        if not isinstance(url, str) or not url.startswith("qqbot-media://image/"):
            raise ValueError("QQ 素材接口未返回 Markdown 图片引用")
        if menu:
            # 官方素材闲置到期；每次发送成功再续本地缓存期限。
            lifetime = min(int(material.get("ttl") or 80 * 86400), 80 * 86400)
            self.cached[digest] = {
                "image_id": image_id,
                "url": url,
                "lifetime": lifetime,
                "touched": time.time(),
                "expires_at": min(
                    float(material.get("expires_at") or time.time() + lifetime),
                    time.time() + lifetime,
                ),
            }
            self.save_menus()
        else:
            self.pending.append(image_id)
            self.save_pending()
        return image_id, url, False

    async def send(
        self,
        bot: Bot,
        event: Event,
        images: list[bytes],
        text: str,
        keys: dict,
        *,
        menu: bool = False,
    ) -> None:
        async with self.lock:
            await self.clean(bot)
            inline = []
            uploaded = []
            try:
                for data in images:
                    image_id, url, reused = await self.upload(bot, data, menu=menu)
                    uploaded.append((image_id, hashlib.sha256(data).hexdigest(), reused))
                    with Image.open(io.BytesIO(data)) as image:
                        width, height = image.size
                    label = "会社选择" if menu else "角色图片"
                    inline.append(f"![{label} #{width}px #{height}px]({url})")
                event._reply_seq += 1
                payload = {
                    "msg_type": 2,
                    "markdown": {"content": "\n\n".join([*inline, text])},
                    "keyboard": keys,
                    "msg_id": event.id,
                    "msg_seq": event._reply_seq,
                    "force_verify_image_resource": True,
                }
                if scene := getattr(event, "message_scene", None):
                    ref = next(
                        (x.partition("=")[-1] for x in scene.ext if x.startswith("msg_idx=")), None
                    )
                    if ref:
                        payload["msg_ref_id"] = ref
                if hasattr(event, "group_openid"):
                    path = f"v2/groups/{quote(event.group_openid, safe='')}/messages"
                else:
                    path = f"v2/users/{quote(event.get_user_id(), safe='')}/messages"
                await api(bot, "POST", path, payload)
                if menu:
                    for _, digest, _ in uploaded:
                        record = self.cached[digest]
                        record["expires_at"] = time.time() + record.get("lifetime", 80 * 86400)
                        record["touched"] = time.time()
                    keep = {digest for _, digest, _ in uploaded}
                    for digest in sorted(
                        self.cached, key=lambda k: self.cached[k].get("touched", 0)
                    ):
                        if len(self.cached) <= 4:
                            break
                        if digest not in keep:
                            self.pending.append(self.cached.pop(digest)["image_id"])
                    self.save_pending()
                    self.save_menus()
            finally:
                # 只回收本插件上传的素材；失败记录跨重启保存，避免占满机器人素材配额。
                await self.clean(bot)


_stores: dict[tuple[Path, Path, str], Materials] = {}


def materials(bot: Bot) -> Materials:
    key = get_plugin_data_dir(), get_plugin_cache_dir(), bot.self_id
    if key not in _stores:
        _stores[key] = Materials(*key)
    return _stores[key]
