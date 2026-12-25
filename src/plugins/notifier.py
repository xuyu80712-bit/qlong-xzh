"""
通知插件：把消息发到飞书 / 企业微信的群机器人 webhook

- 飞书：POST {"msg_type": "text", "content": {"text": "..."}}
- 企业微信：POST {"msgtype": "text", "text": {"content": "..."}}

不配置 webhook_url 时，send() 抛出 ValueError，不静默丢弃消息。
"""
import json
import logging
from datetime import datetime
from typing import Dict, List, Optional

import httpx

from src.core.plugin_manager import PluginBase

logger = logging.getLogger(__name__)

CHANNELS = ("feishu", "wecom")


class NotifierPlugin(PluginBase):
    name = "notifier"
    version = "1.0.0"

    def __init__(self, webhook_url: Optional[str] = None, channel: str = "feishu"):
        self.webhook_url = webhook_url
        self.channel = channel
        if channel not in CHANNELS:
            raise ValueError(f"channel 必须是 {CHANNELS} 之一，收到 {channel!r}")

    def initialize(self) -> None:
        return None

    def get_dependencies(self) -> List[str]:
        return []

    @property
    def configured(self) -> bool:
        return bool(self.webhook_url)

    def _payload(self, text: str) -> dict:
        if self.channel == "feishu":
            return {"msg_type": "text", "content": {"text": text}}
        return {"msgtype": "text", "text": {"content": text}}

    def send(self, text: str) -> bool:
        """同步发送文本消息；成功返回 True。未配置 webhook 时抛出 ValueError"""
        if not self.webhook_url:
            raise ValueError("未配置 webhook_url，无法发送通知")
        body = json.dumps(self._payload(text)).encode("utf-8")
        resp = httpx.post(self.webhook_url, content=body,
                          headers={"Content-Type": "application/json"}, timeout=10)
        ok = 200 <= resp.status_code < 300
        if ok:
            logger.info("通知已发送（%s）", self.channel)
        return ok

    def send_signal(self, stock: str, signal_type: str, score: float,
                    factors: Optional[Dict[str, float]] = None, at: Optional[datetime] = None) -> bool:
        text = f"{at.isoformat() if at else datetime.now().isoformat()} {stock} {signal_type} score={score:.2f}"
        if factors:
            text += " " + " ".join(f"{k}={v:.2f}" for k, v in factors.items())
        return self.send(text)

    async def async_send(self, text: str) -> bool:
        """异步发送文本消息，不阻塞事件循环；成功返回 True。未配置 webhook 时抛出 ValueError"""
        if not self.webhook_url:
            raise ValueError("未配置 webhook_url，无法发送通知")
        body = json.dumps(self._payload(text)).encode("utf-8")
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(self.webhook_url, content=body,
                                     headers={"Content-Type": "application/json"})
        ok = 200 <= resp.status_code < 300
        if ok:
            logger.info("通知已发送（%s）", self.channel)
        return ok
