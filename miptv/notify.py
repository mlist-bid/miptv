import logging
from queue import Empty, Full, Queue
from threading import Event, Thread
from urllib.parse import urlencode
from urllib.request import Request

from .portal import http_json

LOG = logging.getLogger(__name__)


class Notifier:
    def __init__(self, config, transport=http_json):
        self.config, self.transport = config, transport
        self.queue = Queue(maxsize=64)
        self.stop = Event()
        self.thread = Thread(target=self.work, daemon=True, name="notifications")

    def __call__(self, message):
        if not self.config.get("TELEGRAM_TOKEN") or not self.config.get("TELEGRAM_CHAT_ID"):
            return
        try:
            self.queue.put_nowait(message)
        except Full:
            LOG.warning("Очередь уведомлений заполнена")

    def work(self):
        while not self.stop.is_set():
            try:
                text = self.queue.get(timeout=0.25)
            except Empty:
                continue
            token = self.config.get("TELEGRAM_TOKEN")
            chat = self.config.get("TELEGRAM_CHAT_ID")
            if token and chat:
                try:
                    data = urlencode({"chat_id": chat, "text": text}).encode()
                    result = self.transport(Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data), 8)
                    if not result.get("ok"):
                        LOG.warning("Telegram не принял уведомление")
                except Exception:
                    LOG.warning("Не удалось отправить уведомление Telegram")
