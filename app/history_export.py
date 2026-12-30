"""Exports the text history of a chat to one HTML file to read and one JSON file to process."""
import asyncio
import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telethon.errors import FloodWaitError
from telethon.extensions import html as telegram_html

# Fixed offset: the slim image has no time zone database.
LOCAL_TIME = timezone(timedelta(hours=7))
PROGRESS_EVERY = 1000

PAGE_START = """<!doctype html>
<html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
:root{{color-scheme:light dark;--line:#8884;--muted:#777}}
body{{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:auto;padding:0 1rem 3rem}}
header{{position:sticky;top:0;background:Canvas;padding:.75rem 0;border-bottom:1px solid var(--line)}}
h1{{font-size:1.2rem;margin:0}}h2{{font-size:1rem;margin:2rem 0 .5rem}}
input{{font:inherit;width:100%;box-sizing:border-box;margin-top:.5rem;padding:.5rem}}
article{{padding:.6rem 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}}
article div{{white-space:pre-wrap}}small{{color:var(--muted)}}small a{{color:inherit}}
</style>
<header><h1>{title}</h1><small>{subtitle}</small>
<input type="search" placeholder="Tìm trong lịch sử" aria-label="Tìm trong lịch sử"></header>
<main>
"""
PAGE_END = """</main>
<script>
const box=document.querySelector('input'),posts=[...document.querySelectorAll('article')],
days=[...document.querySelectorAll('section')],texts=posts.map(p=>p.textContent.toLowerCase());let wait;
box.oninput=()=>{clearTimeout(wait);wait=setTimeout(()=>{const q=box.value.trim().toLowerCase();
posts.forEach((p,i)=>p.hidden=!texts[i].includes(q));
days.forEach(d=>d.hidden=!d.querySelector('article:not([hidden])'))},200)};
</script></html>
"""


class ExportError(Exception):
    """A refusal whose text can be shown to the user."""


def media_label(message) -> str | None:
    if not message.media:
        return None
    if message.photo:
        return "photo"
    if message.file and message.file.name:
        return f"file: {message.file.name}"
    for kind in ("video", "voice", "audio", "sticker", "gif", "document", "poll", "web_preview"):
        if getattr(message, kind, None):
            return None if kind == "web_preview" else kind
    return "other"


def to_row(message, username: str | None) -> dict | None:
    """None for service messages, such as a changed title or a pinned post."""
    if message.action:
        return None
    text = message.raw_text or ""
    return {
        "id": message.id,
        "date": message.date.isoformat(),
        "text": text,
        "html": telegram_html.unparse(text, message.entities or []),
        "media": media_label(message),
        "reply_to": message.reply_to_msg_id,
        "link": f"https://t.me/{username}/{message.id}" if username else None,
    }


async def find_chat(client, name: str):
    """Accepts @name, a t.me link or a numeric ID."""
    name = re.sub(r"^(https?://)?t\.me/(s/)?", "", name.strip()).strip("/")
    target = int(name) if re.fullmatch(r"-?\d+", name) else name
    try:
        try:
            chat = await client.get_entity(target)
        except ValueError:
            # A numeric ID only resolves once the session has seen the chat.
            await client.get_dialogs()
            chat = await client.get_entity(target)
    except Exception as exc:
        raise ExportError(f"Không mở được {name}. Tài khoản này đã vào channel đó chưa?") from exc
    owned = getattr(chat, "creator", False) or getattr(chat, "admin_rights", None)
    if getattr(chat, "noforwards", False) and not owned:
        raise ExportError("Channel này chặn lưu nội dung, nên không xuất được.")
    return chat


async def read_history(client, chat, on_progress=None) -> list[dict]:
    """Oldest first. Continues after the last message read when Telegram asks to slow down."""
    rows = []
    last_id = 0
    seen = 0
    while True:
        try:
            async for message in client.iter_messages(chat, reverse=True, min_id=last_id):
                last_id = message.id
                row = to_row(message, getattr(chat, "username", None))
                if row:
                    rows.append(row)
                seen += 1
                if on_progress and seen % PROGRESS_EVERY == 0:
                    await on_progress(len(rows))
            return rows
        except FloodWaitError as exc:
            await asyncio.sleep(exc.seconds + 1)


def write_files(directory: Path, name: str, title: str, rows: list[dict]) -> list[Path]:
    stem = re.sub(r"[^\w-]+", "_", name).strip("_") or "history"
    json_path = directory / f"{stem}.json"
    html_path = directory / f"{stem}.html"

    data = [{key: value for key, value in row.items() if key != "html"} for row in rows]
    json_path.write_text(
        json.dumps({"title": title, "count": len(rows), "messages": data}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    with html_path.open("w", encoding="utf-8") as page:
        exported = datetime.now(LOCAL_TIME).strftime("%d/%m/%Y %H:%M")
        page.write(PAGE_START.format(
            title=html.escape(title), subtitle=f"{len(rows)} tin · xuất lúc {exported} · giờ Việt Nam"
        ))
        day = None
        for row in rows:
            when = datetime.fromisoformat(row["date"]).astimezone(LOCAL_TIME)
            if when.date() != day:
                page.write("</section>\n" if day else "")
                day = when.date()
                page.write(f"<section><h2>{day:%d/%m/%Y}</h2>\n")
            stamp = f"{when:%H:%M} · #{row['id']}"
            if row["link"]:
                stamp = f'<a href="{html.escape(row["link"])}">{stamp}</a>'
            if row["reply_to"]:
                stamp += f" · trả lời #{row['reply_to']}"
            if row["media"]:
                stamp += f" · [{html.escape(row['media'])}]"
            page.write(f"<article><small>{stamp}</small><div>{row['html']}</div></article>\n")
        page.write("</section>\n" if day else "")
        page.write(PAGE_END)
    return [html_path, json_path]
