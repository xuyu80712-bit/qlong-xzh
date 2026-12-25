"""
邮件通知：通过 SMTP 发送（默认适配 QQ 邮箱）

配置放在项目根目录的 `.env` 文件（已加入 .gitignore，不会提交到仓库）：

    SMTP_HOST=smtp.qq.com
    SMTP_PORT=465
    SMTP_USER=your_account@qq.com
    SMTP_PASS=<授权码>
    SMTP_TO=your_account@qq.com

也可以在构造时显式传入，或通过环境变量设置。
"""
import logging
import os
import smtplib
import ssl
from email.header import Header
from email.mime.text import MIMEText
from typing import Optional

logger = logging.getLogger(__name__)

QQ_SMTP_HOST = "smtp.qq.com"
QQ_SMTP_PORT = 465


def _load_env(path: str = ".env") -> None:
    """从 .env 读入环境变量（已存在的环境变量优先）"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


class EmailNotifier:
    """用 SMTP 发邮件；未配置凭据时 send() 抛出 ValueError"""

    def __init__(
        self,
        smtp_host: Optional[str] = None,
        smtp_port: Optional[int] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        to: Optional[str] = None,
    ):
        _load_env()
        self.smtp_host = smtp_host or os.environ.get("SMTP_HOST", QQ_SMTP_HOST)
        self.smtp_port = int(smtp_port or os.environ.get("SMTP_PORT", QQ_SMTP_PORT))
        self.username = username or os.environ.get("SMTP_USER")
        self.password = password or os.environ.get("SMTP_PASS")
        self.to = to or os.environ.get("SMTP_TO", self.username)

    @property
    def configured(self) -> bool:
        return bool(self.username and self.password)

    def send(self, subject: str, body: str) -> bool:
        if not self.configured:
            raise ValueError("未配置 SMTP_USER / SMTP_PASS，无法发送邮件")
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = self.username
        msg["To"] = self.to
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, context=context, timeout=15) as server:
            server.login(self.username, self.password)
            server.sendmail(self.username, [self.to], msg.as_string())
        logger.info("邮件已发送到 %s", self.to)
        return True

    def send_signal(self, stock: str, signal_type: str, score: float,
                    factors: Optional[dict] = None) -> bool:
        lines = [f"股票：{stock}", f"信号：{signal_type}", f"得分：{score:.2f}"]
        if factors:
            lines.append("因子：" + " ".join(f"{k}={v:.2f}" for k, v in factors.items()))
        return self.send(f"信号提醒：{stock} {signal_type}", "\n".join(lines))
