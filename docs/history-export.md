# Export a channel's history

In Telegram, open **Saved Messages** of the account Blue is signed in with and send one of:

```text
/export @channel_name
/export https://t.me/channel_name
/export -1001234567890
```

Blue replies there with an HTML file to read and search, and a JSON file to process. It contains the
text of every message; photos and files are only named, not downloaded. A numeric ID needs the
account to be a member of the chat. A chat that blocks saving content is refused, unless the
account is its owner or an admin.

One export runs at a time and copying continues meanwhile. A restart ends a running export; send
the command again.
