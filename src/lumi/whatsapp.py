"""WhatsApp, through WAHA: reads the owner's messages and sends the replies."""

import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger("uvicorn.error")

SESSION = "default"
# WhatsApp's name for each kind of content, and the name Lumi stores.
ATTACHMENTS = {
    "audioMessage": "audio",
    "imageMessage": "image",
    "stickerMessage": "sticker",
    "videoMessage": "video",
    "ptvMessage": "video",
    "documentMessage": "document",
    "locationMessage": "location",
    "liveLocationMessage": "location",
    "contactMessage": "contact",
    "contactsArrayMessage": "contact",
    "pollCreationMessage": "poll",
    "pollCreationMessageV2": "poll",
    "pollCreationMessageV3": "poll",
}


@dataclass(frozen=True)
class Message:
    # WhatsApp's own identifier. It is the same when a notice is repeated.
    whatsapp_id: str
    chat_id: str
    # Seconds since 1970.
    sent_at: int
    text: str
    attachment: str | None


def is_signed(body: bytes, signature: str, key: str) -> bool:
    """Tell whether the notice was signed with the secret shared with WAHA."""
    if not key:
        return False
    expected = hmac.new(key.encode(), body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


class Waha:
    def __init__(self, url: str, api_key: str, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(
            base_url=url, headers={"X-Api-Key": api_key}, timeout=10, transport=transport
        )
        # A person's LID never changes, so each one is looked up once.
        self.lids: dict[str, str] = {}

    def phone_of(self, lid: str) -> str | None:
        """Return the phone behind a LID, WhatsApp's internal code for a person."""
        response = self.http.get(f"/api/{SESSION}/lids/{lid}")
        response.raise_for_status()
        return response.json().get("pn")

    def lid_of(self, phone: str) -> str | None:
        """Return the LID of a phone, asking WhatsApp if WAHA doesn't know it yet."""
        if phone not in self.lids:
            response = self.http.get(f"/api/{SESSION}/lids/pn/{phone}@c.us")
            response.raise_for_status()
            lid = response.json().get("lid")
            if not lid:
                response = self.http.get(
                    "/api/contacts/check-exists",
                    params={"session": SESSION, "phone": phone},
                    timeout=30,
                )
                response.raise_for_status()
                lid = response.json().get("chatId") or ""
            if not lid.endswith("@lid"):
                return None
            self.lids[phone] = lid
        return self.lids[phone]

    def send_text(self, chat_id: str, text: str) -> None:
        response = self.http.post(
            "/api/sendText",
            # Without the preview, WAHA doesn't open the links Lumi writes.
            json={"session": SESSION, "chatId": chat_id, "text": text, "linkPreview": False},
            timeout=60,
        )
        response.raise_for_status()

    def mark_read(self, chat_id: str, message_ids: list[str]) -> None:
        self.post("/api/sendSeen", chatId=chat_id, messageIds=message_ids)

    def set_typing(self, chat_id: str, typing: bool) -> None:
        self.post("/api/startTyping" if typing else "/api/stopTyping", chatId=chat_id)

    def post(self, path: str, **body: Any) -> None:
        self.http.post(path, json={"session": SESSION, **body}).raise_for_status()

    def is_connected(self) -> bool:
        response = self.http.get(f"/api/sessions/{SESSION}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return response.json().get("status") == "WORKING"

    def messages(self, chat_id: str, since: int, from_lumi: bool) -> list[dict[str, Any]]:
        """Return the last messages from one side of the chat, oldest first."""
        response = self.http.get(
            f"/api/{SESSION}/chats/{chat_id}/messages",
            params={
                "limit": 100,
                "downloadMedia": "false",
                "filter.timestamp.gte": since,
                "filter.fromMe": str(from_lumi).lower(),
            },
        )
        response.raise_for_status()
        return sorted(response.json(), key=lambda message: message["timestamp"])


def read_message(payload: dict[str, Any], owner_phone: str, waha: Waha) -> Message | None:
    """Return the message if the owner wrote it in the private chat, or None."""
    if payload.get("fromMe") or not is_owner(payload, owner_phone, waha):
        return None
    text = payload.get("body") or ""
    content = raw(payload).get("Message") or {}
    attachment = find_attachment(content)
    if not text and not attachment:
        # The names of the fields say what it was without revealing the content.
        log.warning("Ignored a message of an unknown kind: %s", ", ".join(sorted(content)))
        return None
    return Message(
        # The full identifier includes the chat, which can be a phone or a LID.
        whatsapp_id=payload["id"].rsplit("_", 1)[-1],
        chat_id=payload["from"],
        sent_at=int(payload["timestamp"]),
        text=text,
        attachment=attachment,
    )


def is_owner(payload: dict[str, Any], owner_phone: str, waha: Waha) -> bool:
    chat_id = payload.get("from") or ""
    if not owner_phone:
        return False
    if chat_id.endswith("@c.us"):
        return digits(chat_id) == owner_phone
    if not chat_id.endswith("@lid"):
        return False  # A group, a channel or a status.
    phone = (raw(payload).get("Info") or {}).get("SenderAlt") or waha.phone_of(chat_id)
    if phone:
        return digits(phone) == owner_phone
    # WAHA may not know a LID the first time it writes, so check the other way.
    if chat_id == waha.lid_of(owner_phone):
        return True
    log.warning("Ignored a message: WhatsApp doesn't say which phone sent it.")
    return False


def raw(payload: dict[str, Any]) -> dict[str, Any]:
    """The message as WhatsApp sent it, before WAHA simplified it."""
    return payload.get("_data") or {}


def digits(address: str) -> str:
    """Take the phone from an address such as 573000000000:12@s.whatsapp.net."""
    return address.split("@")[0].split(":")[0]


def find_attachment(content: dict[str, Any]) -> str | None:
    for name, attachment in ATTACHMENTS.items():
        if content.get(name):
            return attachment
    # Disappearing and view-once messages carry the real one inside.
    for wrapper in content.values():
        if isinstance(wrapper, dict) and isinstance(wrapper.get("message"), dict):
            if found := find_attachment(wrapper["message"]):
                return found
    return None
