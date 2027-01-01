#!/usr/bin/env python3
"""Append new public Patreon quips to the local Markdown archive.

Usage:
    python3 quips/scrape_patreon_quips.py
    python3 quips/scrape_patreon_quips.py --output path/to/archive.md

Creator details and the default archive filename template are loaded from the
adjacent patreon_config.json file. Start by copying
quips/patreon_config.example.json to quips/patreon_config.json, then replace
the example values. Featured images are downloaded beside the archive in an
archive-specific images directory. Discord export runs when
discord_public_webhook and discord_start_date are configured in the local
patreon_config.json. Set discord_start_date to the inclusive YYYY-MM-DD date
from which quips should be exported. Export runs on each scraper run.
Flickr uploads require API/OAuth credentials and a photoset ID in the local
config; new quips with featured images are uploaded publicly to that set before
Discord sends one message with both Patreon and Flickr links.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse, urlsplit
from urllib.request import Request, urlopen


API_PATH = "/api/quick_posts_feed/v1"
PAGE_SIZE = 10
CONFIG_PATH = Path(__file__).with_name("patreon_config.json")
DISCORD_STATE_PATH = CONFIG_PATH.with_name("Patreon_Discord_Exported.json")
FLICKR_STATE_PATH = CONFIG_PATH.with_name("Patreon_Flickr_Exported.json")
DISCORD_MESSAGE_LIMIT = 2000
FLICKR_UPLOAD_URL = "https://up.flickr.com/services/upload/"
FLICKR_API_URL = "https://www.flickr.com/services/rest/"
ARCHIVE_FOOTER = (
    ". Entries are listed newest first; Patreon displayed the newest entry "
    "as “Yesterday” when collected.\n\n"
)

SAVED_LINK_RE = re.compile(r"(?m)^\[Patreon quip\]\((https?://[^)\s]+)\)")


def load_config() -> dict[str, str]:
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"Could not read creator config {CONFIG_PATH}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Creator config {CONFIG_PATH} is not valid JSON.") from exc

    if not isinstance(config, dict):
        raise RuntimeError(f"Creator config {CONFIG_PATH} must contain a JSON object.")
    required = (
        "campaign_id",
        "creator_name",
        "creator_slug",
        "platform_url",
        "profile_url",
        "user_agent",
        "archive_filename_template",
    )
    missing = [
        key
        for key in required
        if not isinstance(config.get(key), str) or not config[key].strip()
    ]
    if missing:
        raise RuntimeError(
            f"Scraper config {CONFIG_PATH} must define non-empty string values for: "
            + ", ".join(missing)
        )
    archive_template = config["archive_filename_template"]
    try:
        archive_name = archive_template.format(year=datetime.now().year)
    except (IndexError, KeyError, ValueError) as exc:
        raise RuntimeError(
            "archive_filename_template must be a valid format string using {year}."
        ) from exc
    if (
        "{year}" not in archive_template
        or Path(archive_name).name != archive_name
        or "\\" in archive_name
    ):
        raise RuntimeError(
            "archive_filename_template must be a filename containing the {year} "
            "placeholder."
        )
    start_date = config.get("discord_start_date", "")
    if not isinstance(start_date, str):
        raise RuntimeError("discord_start_date must be an ISO date string.")
    if start_date:
        try:
            parsed_start_date = date.fromisoformat(start_date)
        except ValueError as exc:
            raise RuntimeError(
                "discord_start_date must use YYYY-MM-DD format."
            ) from exc
        if parsed_start_date.isoformat() != start_date:
            raise RuntimeError("discord_start_date must use YYYY-MM-DD format.")
    webhook_url = config.get("discord_public_webhook", "")
    if not isinstance(webhook_url, str):
        raise RuntimeError("discord_public_webhook must be a string.")
    flickr_keys = (
        "flickr_api_key",
        "flickr_api_secret",
        "flickr_oauth_token",
        "flickr_oauth_token_secret",
        "flickr_photoset_id",
    )
    invalid_flickr_values = [
        key for key in flickr_keys if not isinstance(config.get(key, ""), str)
    ]
    if invalid_flickr_values:
        raise RuntimeError(
            "Flickr config values must be strings: "
            + ", ".join(invalid_flickr_values)
        )
    flickr_values = [config.get(key, "").strip() for key in flickr_keys]
    if any(flickr_values) and not all(flickr_values):
        raise RuntimeError(
            "Flickr export requires all of these config values: "
            + ", ".join(flickr_keys)
        )
    if flickr_values[-1] and not flickr_values[-1].isdigit():
        raise RuntimeError("flickr_photoset_id must contain only digits.")
    return config


def discord_webhook(config: dict[str, str]) -> tuple[str, date] | None:
    webhook_url = config.get("discord_public_webhook", "").strip()
    if not webhook_url:
        return None

    start_date = config.get("discord_start_date", "")
    if not start_date:
        raise RuntimeError(
            f"Set discord_start_date in {CONFIG_PATH} before enabling Discord export."
        )
    try:
        parsed_start_date = date.fromisoformat(start_date)
    except ValueError as exc:
        raise RuntimeError("discord_start_date must use YYYY-MM-DD format.") from exc

    try:
        parsed_url = urlsplit(webhook_url)
        webhook_port = parsed_url.port
    except ValueError as exc:
        raise RuntimeError(
            "discord_public_webhook must contain an HTTPS Discord webhook URL."
        ) from exc
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname not in ("discord.com", "discordapp.com")
        or parsed_url.username is not None
        or parsed_url.password is not None
        or webhook_port not in (None, 443)
        or not re.fullmatch(r"/api/webhooks/\d+/[^/]+", parsed_url.path)
    ):
        raise RuntimeError(
            "discord_public_webhook must contain an HTTPS Discord webhook URL."
        )
    return webhook_url, parsed_start_date


def discord_webhook_key(webhook_url: str) -> str:
    webhook_id = urlsplit(webhook_url).path.split("/")[3]
    return hashlib.sha256(webhook_id.encode("utf-8")).hexdigest()


def discord_exported_ids(webhook_url: str) -> set[str]:
    try:
        state = json.loads(DISCORD_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Discord export state {DISCORD_STATE_PATH} is not valid JSON."
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not read Discord export state {DISCORD_STATE_PATH}: {exc}"
        ) from exc
    if not isinstance(state, dict):
        raise RuntimeError(
            f"Discord export state {DISCORD_STATE_PATH} must contain a JSON object."
        )

    webhook_key = discord_webhook_key(webhook_url)
    exported_ids = state.get(webhook_key, [])
    if not isinstance(exported_ids, list) or any(
        not isinstance(post_id, str) for post_id in exported_ids
    ):
        raise RuntimeError(
            f"Discord export state for the configured webhook is invalid."
        )
    return set(exported_ids)


def save_discord_exported_ids(webhook_url: str, exported_ids: set[str]) -> None:
    try:
        state = json.loads(DISCORD_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Discord export state {DISCORD_STATE_PATH} is not valid JSON."
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not read Discord export state {DISCORD_STATE_PATH}: {exc}"
        ) from exc
    if not isinstance(state, dict):
        raise RuntimeError(
            f"Discord export state {DISCORD_STATE_PATH} must contain a JSON object."
        )

    webhook_key = discord_webhook_key(webhook_url)
    state[webhook_key] = sorted(exported_ids)
    temporary_path = DISCORD_STATE_PATH.with_name(
        f"{DISCORD_STATE_PATH.name}.{os.getpid()}.tmp"
    )
    try:
        temporary_path.write_text(
            json.dumps(state, indent=2) + "\n", encoding="utf-8"
        )
        temporary_path.replace(DISCORD_STATE_PATH)
    except OSError as exc:
        raise RuntimeError(
            f"Could not save Discord export state {DISCORD_STATE_PATH}: {exc}"
        ) from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def published_date(post: dict) -> date | None:
    published_at = post.get("attributes", {}).get("published_at")
    if not published_at:
        return None
    try:
        return datetime.fromisoformat(published_at.replace("Z", "+00:00")).date()
    except (AttributeError, ValueError) as exc:
        raise RuntimeError(
            f"Invalid published_at value for Patreon post {post.get('id')}: "
            f"{published_at}"
        ) from exc


def discord_http_error(exc: HTTPError, post_id: str) -> RuntimeError:
    response_body = exc.read().decode("utf-8", errors="replace")
    try:
        response_data = json.loads(response_body)
    except json.JSONDecodeError:
        response_data = {}
    details = []
    if isinstance(response_data, dict):
        message = response_data.get("message")
        code = response_data.get("code")
        retry_after = response_data.get("retry_after")
        if isinstance(message, str) and message:
            details.append(message)
        if code is not None:
            details.append(f"Discord error code {code}")
        if retry_after is not None:
            details.append(f"retry after {retry_after} seconds")

    suggestions = {
        400: "Check the message payload and Discord's character limit.",
        401: "The webhook token is invalid or has been rotated.",
        403: "The webhook is not permitted to post in its channel.",
        404: "The webhook may have been deleted or its URL is incorrect.",
        429: "Discord rate-limited the webhook; retry after the indicated delay.",
    }
    detail_text = f" {' '.join(details)}" if details else ""
    suggestion = suggestions.get(exc.code)
    suggestion_text = f" {suggestion}" if suggestion else ""
    return RuntimeError(
        f"Discord rejected Patreon post {post_id} with HTTP {exc.code}."
        f"{detail_text}{suggestion_text}"
    )


def send_discord_post(
    post: dict,
    webhook_url: str,
    config: dict[str, str],
    flickr_url: str | None = None,
) -> None:
    attributes = post.get("attributes", {})
    post_id = str(post.get("id", ""))
    post_url = attributes.get("url") or (
        f"{config['platform_url'].rstrip('/')}/{config['creator_slug']}/posts/{post_id}"
    )
    post_date = published_date(post)
    date_label = (
        post_date.strftime("%B %d, %Y").replace(" 0", " ")
        if post_date
        else "Date unavailable"
    )
    body = render_post_body(post)
    post_links = (
        f"Patreon: {post_url}\nFlickr: {flickr_url}"
        if flickr_url
        else post_url
    )
    content = f"**{date_label}**\n{body}\n\n{post_links}"
    if len(content) > DISCORD_MESSAGE_LIMIT:
        raise RuntimeError(
            f"Patreon post {post_id} exceeds Discord's "
            f"{DISCORD_MESSAGE_LIMIT}-character message limit."
        )

    request = Request(
        webhook_url,
        data=json.dumps(
            {"content": content, "allowed_mentions": {"parse": []}}
        ).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": config["user_agent"],
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(
                    f"Discord rejected Patreon post {post_id} with HTTP "
                    f"{response.status}."
                )
    except HTTPError as exc:
        raise discord_http_error(exc, post_id) from exc
    except (URLError, TimeoutError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        raise RuntimeError(
            f"Discord delivery failed for Patreon post {post_id}: {reason}"
        ) from exc


def export_discord_posts(
    posts: list[dict],
    webhook_url: str,
    config: dict[str, str],
    flickr_urls: dict[str, str] | None = None,
) -> int:
    exported_ids = discord_exported_ids(webhook_url)
    pending_posts = []
    pending_ids = set()
    for post in reversed(posts):
        post_id = str(post.get("id", ""))
        if post_id and post_id not in exported_ids and post_id not in pending_ids:
            if flickr_configured(config) and not (flickr_urls or {}).get(post_id):
                print(
                    f"Discord export skipped Patreon post {post_id}: "
                    "Flickr upload is not complete."
                )
                continue
            pending_posts.append(post)
            pending_ids.add(post_id)

    print(
        f"Discord export found {len(pending_ids)} eligible quip(s): "
        f"{len(exported_ids.intersection(pending_ids))} already exported, "
        f"{len(pending_posts)} to send."
    )
    for post in pending_posts:
        post_id = str(post["id"])
        send_discord_post(
            post, webhook_url, config, (flickr_urls or {}).get(post_id)
        )
        exported_ids.add(str(post["id"]))
        save_discord_exported_ids(webhook_url, exported_ids)
        print(f"Exported Patreon post {post['id']} to Discord.")
    return len(pending_posts)


def flickr_configured(config: dict[str, str]) -> bool:
    return bool(config.get("flickr_api_key", "").strip())


def flickr_destination_key(config: dict[str, str]) -> str:
    destination = f"{config['flickr_api_key']}:{config['flickr_photoset_id']}"
    return hashlib.sha256(destination.encode("utf-8")).hexdigest()


def load_flickr_state(config: dict[str, str]) -> dict:
    try:
        state = json.loads(FLICKR_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Flickr export state {FLICKR_STATE_PATH} is not valid JSON."
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"Could not read Flickr export state {FLICKR_STATE_PATH}: {exc}"
        ) from exc
    if not isinstance(state, dict):
        raise RuntimeError(
            f"Flickr export state {FLICKR_STATE_PATH} must contain a JSON object."
        )

    key = flickr_destination_key(config)
    destination_state = state.get(key, {"uploaded": {}, "exported": []})
    if not isinstance(destination_state, dict):
        raise RuntimeError("Flickr export state for the configured photoset is invalid.")
    uploaded = destination_state.get("uploaded", {})
    exported = destination_state.get("exported", [])
    if (
        not isinstance(uploaded, dict)
        or any(not isinstance(post_id, str) or not isinstance(photo_id, str)
               for post_id, photo_id in uploaded.items())
        or not isinstance(exported, list)
        or any(not isinstance(post_id, str) for post_id in exported)
    ):
        raise RuntimeError("Flickr export state for the configured photoset is invalid.")
    return state


def save_flickr_state(config: dict[str, str], state: dict) -> None:
    temporary_path = FLICKR_STATE_PATH.with_name(
        f"{FLICKR_STATE_PATH.name}.{os.getpid()}.tmp"
    )
    try:
        temporary_path.write_text(
            json.dumps(state, indent=2) + "\n", encoding="utf-8"
        )
        temporary_path.replace(FLICKR_STATE_PATH)
    except OSError as exc:
        raise RuntimeError(
            f"Could not save Flickr export state {FLICKR_STATE_PATH}: {exc}"
        ) from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def flickr_state_for_destination(config: dict[str, str], state: dict) -> dict:
    key = flickr_destination_key(config)
    return state.setdefault(key, {"uploaded": {}, "exported": []})


def flickr_oauth_parameters(config: dict[str, str]) -> dict[str, str]:
    return {
        "oauth_consumer_key": config["flickr_api_key"],
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(datetime.now().timestamp())),
        "oauth_token": config["flickr_oauth_token"],
        "oauth_version": "1.0",
    }


def flickr_signature(
    method: str, url: str, parameters: dict[str, str], config: dict[str, str]
) -> str:
    normalized = "&".join(
        f"{quote(key, safe='~')}={quote(value, safe='~')}"
        for key, value in sorted(
            (str(key), str(value))
            for key, value in parameters.items()
            if key not in ("oauth_signature", "photo")
        )
    )
    base_string = "&".join(
        (
            quote(method.upper(), safe="~"),
            quote(url, safe="~"),
            quote(normalized, safe="~"),
        )
    )
    signing_key = (
        f"{quote(config['flickr_api_secret'], safe='~')}&"
        f"{quote(config['flickr_oauth_token_secret'], safe='~')}"
    )
    digest = hmac.new(
        signing_key.encode("utf-8"),
        base_string.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def flickr_signed_parameters(
    url: str, parameters: dict[str, str], config: dict[str, str]
) -> dict[str, str]:
    signed = {**parameters, **flickr_oauth_parameters(config)}
    signed["oauth_signature"] = flickr_signature("POST", url, signed, config)
    return signed


def flickr_http_error(exc: HTTPError, action: str) -> RuntimeError:
    response_body = exc.read().decode("utf-8", errors="replace")
    details = ""
    try:
        response_xml = ET.fromstring(response_body)
        error_node = response_xml.find(".//err")
        if error_node is not None:
            code = error_node.get("code")
            message = error_node.get("msg")
            values = []
            if code:
                values.append(f"Flickr error code {code}")
            if message:
                values.append(message)
            if values:
                details = " " + ": ".join(values)
    except ET.ParseError:
        pass
    return RuntimeError(
        f"Flickr {action} failed with HTTP {exc.code}.{details}"
    )


def flickr_response_error(response_body: bytes, action: str) -> None:
    try:
        response = ET.fromstring(response_body)
    except ET.ParseError as exc:
        raise RuntimeError(f"Flickr {action} returned invalid XML.") from exc
    if response.get("stat") != "fail":
        return
    error_node = response.find(".//err")
    if error_node is None:
        raise RuntimeError(f"Flickr {action} failed without an error description.")
    code = error_node.get("code", "unknown")
    message = error_node.get("msg", "No error message provided")
    raise RuntimeError(f"Flickr {action} failed (code {code}): {message}")


def flickr_upload_photo(
    image_path: Path, post: dict, config: dict[str, str]
) -> str:
    attributes = post.get("attributes", {})
    post_id = str(post.get("id", ""))
    title = attributes.get("title") or f"Patreon Quip {post_id}"
    post_url = attributes.get("url") or (
        f"{config['platform_url'].rstrip('/')}/{config['creator_slug']}/posts/{post_id}"
    )
    description = f"{render_post_body(post)}\n\nPatreon: {post_url}"
    parameters = {
        "api_key": config["flickr_api_key"],
        "title": title,
        "description": description,
        "tags": "Patreon Quip",
        "is_public": "1",
        "is_friend": "0",
        "is_family": "0",
    }
    signed = flickr_signed_parameters(FLICKR_UPLOAD_URL, parameters, config)
    boundary = f"----PatreonQuip{secrets.token_hex(16)}"
    parts = []
    for name, value in signed.items():
        parts.extend(
            (
                f"--{boundary}\r\n".encode("ascii"),
                (
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                ).encode("utf-8"),
                value.encode("utf-8"),
                b"\r\n",
            )
        )
    content_type = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
    parts.extend(
        (
            f"--{boundary}\r\n".encode("ascii"),
            (
                f'Content-Disposition: form-data; name="photo"; '
                f'filename="{image_path.name}"\r\n'
            ).encode("utf-8"),
            f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
            image_path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode("ascii"),
        )
    )
    request = Request(
        FLICKR_UPLOAD_URL,
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=60) as response:
            response_body = response.read()
    except HTTPError as exc:
        raise flickr_http_error(exc, f"upload for Patreon post {post_id}") from exc
    except (URLError, TimeoutError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        raise RuntimeError(
            f"Flickr upload failed for Patreon post {post_id}: {reason}"
        ) from exc

    flickr_response_error(response_body, f"upload for Patreon post {post_id}")
    try:
        response = ET.fromstring(response_body)
        photo_id = response.findtext(".//photoid")
    except ET.ParseError as exc:
        raise RuntimeError(
            f"Flickr upload for Patreon post {post_id} returned invalid XML."
        ) from exc
    if not photo_id:
        raise RuntimeError(
            f"Flickr upload for Patreon post {post_id} returned no photo ID."
        )
    return photo_id


def flickr_add_to_photoset(photo_id: str, post_id: str, config: dict[str, str]) -> None:
    parameters = {
        "api_key": config["flickr_api_key"],
        "method": "flickr.photosets.addPhoto",
        "photoset_id": config["flickr_photoset_id"],
        "photo_id": photo_id,
        "format": "json",
        "nojsoncallback": "1",
    }
    signed = flickr_signed_parameters(FLICKR_API_URL, parameters, config)
    request = Request(
        FLICKR_API_URL,
        data=urlencode(signed).encode("ascii"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            response_body = response.read()
    except HTTPError as exc:
        raise flickr_http_error(
            exc, f"adding Patreon post {post_id} to the photoset"
        ) from exc
    except (URLError, TimeoutError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        raise RuntimeError(
            f"Could not add Patreon post {post_id} to the Flickr photoset: {reason}"
        ) from exc
    try:
        data = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Flickr photoset update for Patreon post {post_id} returned invalid JSON."
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(
            f"Flickr photoset update for Patreon post {post_id} returned invalid JSON."
        )
    if data.get("stat") != "ok":
        error = data.get("message", "No error message provided")
        code = data.get("code", "unknown")
        if str(code) == "3":
            return
        raise RuntimeError(
            f"Could not add Patreon post {post_id} to the Flickr photoset "
            f"(code {code}): {error}"
        )


def export_flickr_posts(
    posts: list[dict], image_paths: dict[str, Path], config: dict[str, str]
) -> int:
    state = load_flickr_state(config)
    destination = flickr_state_for_destination(config, state)
    uploaded = destination["uploaded"]
    exported_ids = set(destination["exported"])
    sent_count = 0

    for post in reversed(posts):
        post_id = str(post.get("id", ""))
        if not post_id or post_id in exported_ids:
            continue
        image_path = image_paths.get(post_id)
        if not image_path:
            print(f"Flickr export skipped Patreon post {post_id}: no featured image.")
            continue
        if not image_path.is_file():
            raise RuntimeError(
                f"Flickr export could not find the saved image for Patreon post {post_id}: "
                f"{image_path}"
            )
        photo_id = uploaded.get(post_id)
        if not photo_id:
            photo_id = flickr_upload_photo(image_path, post, config)
            uploaded[post_id] = photo_id
            save_flickr_state(config, state)
            print(f"Uploaded Patreon post {post_id} to Flickr as photo {photo_id}.")
        flickr_add_to_photoset(photo_id, post_id, config)
        exported_ids.add(post_id)
        destination["exported"] = sorted(exported_ids)
        save_flickr_state(config, state)
        print(
            f"Added Flickr photo {photo_id} for Patreon post {post_id} to the "
            "configured photoset."
        )
        sent_count += 1
    return sent_count


def flickr_photo_url(photo_id: str) -> str:
    return f"https://www.flickr.com/photo.gne?id={quote(photo_id, safe='')}"


def flickr_exported_links(
    posts: list[dict], config: dict[str, str]
) -> dict[str, str]:
    state = load_flickr_state(config)
    destination = flickr_state_for_destination(config, state)
    uploaded = destination["uploaded"]
    exported_ids = set(destination["exported"])
    return {
        post_id: flickr_photo_url(uploaded[post_id])
        for post in posts
        if (post_id := str(post.get("id", "")))
        and post_id in exported_ids
        and post_id in uploaded
    }


def initial_feed_params(config: dict[str, str]) -> dict[str, str]:
    return {
        "filter[campaign_id]": config["campaign_id"],
        "fields[launcher-feed-section]": "footer",
        "fields[launcher-feed-item]": "",
        "fields[feed-card-quick-post]": "",
        "fields[post]": "content_json_string,published_at,url,post_type,title,image",
        "include": "items,items.card_quick_post,items.card_quick_post.post",
        "json-api-version": "1.0",
        "json-api-use-default-includes": "false",
        "json-api-use-default-fields": "false",
    }


def page_feed_params(config: dict[str, str]) -> dict[str, str]:
    return {
        "filter[campaign_id]": config["campaign_id"],
        "fields[launcher-feed-item]": "",
        "fields[feed-card-quick-post]": "",
        "fields[post]": "content_json_string,published_at,url,post_type,title,image",
        "include": "card_quick_post,card_quick_post.post",
        "page[size]": str(PAGE_SIZE),
        "json-api-version": "1.0",
        "json-api-use-default-includes": "false",
        "json-api-use-default-fields": "false",
    }


def fetch_json(
    path: str, params: dict[str, str], config: dict[str, str]
) -> dict:
    url = (
        f"{config['platform_url'].rstrip('/')}{API_PATH}{path}"
        f"?{urlencode(params)}"
    )
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.api+json",
            "Referer": config["profile_url"],
            "User-Agent": config["user_agent"],
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"Patreon request failed for {url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Patreon returned invalid JSON for {url}") from exc


def get_feed_posts(payload: dict) -> list[dict]:
    included = {
        (item.get("type"), item.get("id")): item
        for item in payload.get("included", [])
    }
    posts = []

    for item in payload.get("data", []):
        if item.get("type") == "launcher-feed-section":
            feed_items = (
                item.get("relationships", {})
                .get("items", {})
                .get("data", [])
            )
        else:
            feed_items = [item]

        for feed_item_ref in feed_items:
            feed_item = included.get(
                (feed_item_ref.get("type"), feed_item_ref.get("id")),
                feed_item_ref,
            )
            card_ref = (
                feed_item.get("relationships", {})
                .get("card_quick_post", {})
                .get("data")
            )
            if not card_ref:
                continue
            card = included.get((card_ref.get("type"), card_ref.get("id")))
            if not card:
                continue
            post_ref = card.get("relationships", {}).get("post", {}).get("data")
            if not post_ref:
                continue
            post = included.get((post_ref.get("type"), post_ref.get("id")))
            if post:
                posts.append(post)
    return posts


def next_cursor(payload: dict) -> str | None:
    return (
        payload.get("meta", {})
        .get("pagination", {})
        .get("cursors", {})
        .get("next")
    )


def saved_post_ids(markdown: str, config: dict[str, str]) -> set[str]:
    platform_host = urlparse(config["platform_url"]).netloc
    post_path_re = re.compile(r"/posts/(?:[^/\s)]*-)?(\d+)(?:[/?#]|$)")
    ids = set()
    for link in SAVED_LINK_RE.finditer(markdown):
        url = urlparse(link.group(1))
        if url.netloc != platform_host:
            continue
        post_path = post_path_re.search(url.path)
        if post_path:
            ids.add(post_path.group(1))
    return ids


def render_inline(node: dict) -> str:
    if node.get("type") == "text":
        text = node.get("text", "")
        for mark in node.get("marks", []):
            mark_type = mark.get("type")
            if mark_type == "link":
                href = mark.get("attrs", {}).get("href", "")
                if href and href != text:
                    text = f"[{text}]({href})"
            elif mark_type == "bold":
                text = f"**{text}**"
            elif mark_type == "italic":
                text = f"*{text}*"
            elif mark_type == "strike":
                text = f"~~{text}~~"
            elif mark_type == "code":
                text = f"`{text}`"
        return text
    if node.get("type") == "hardBreak":
        return "  \n"
    return "".join(render_inline(child) for child in node.get("content", []))


def render_block(node: dict) -> str:
    node_type = node.get("type")
    children = node.get("content", [])
    if node_type == "paragraph":
        return "".join(render_inline(child) for child in children)
    if node_type == "heading":
        level = max(1, min(int(node.get("attrs", {}).get("level", 2)), 6))
        return "#" * level + " " + "".join(
            render_inline(child) for child in children
        )
    if node_type == "blockquote":
        return "\n".join(f"> {render_block(child)}" for child in children)
    if node_type == "codeBlock":
        code = "".join(render_inline(child) for child in children)
        return f"```\n{code}\n```"
    if node_type in ("bulletList", "orderedList"):
        lines = []
        for index, child in enumerate(children, start=1):
            prefix = "- " if node_type == "bulletList" else f"{index}. "
            lines.append(prefix + render_block(child).replace("\n", "\n  "))
        return "\n".join(lines)
    if node_type == "listItem":
        return "\n".join(render_block(child) for child in children)
    return "".join(render_block(child) for child in children)


def render_post_body(post: dict) -> str:
    raw = post.get("attributes", {}).get("content_json_string") or ""
    if not raw:
        return "_No text content._"
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Invalid rich-text content for Patreon post {post.get('id')}"
        ) from exc
    blocks = [
        rendered
        for rendered in (
            render_block(node) for node in document.get("content", [])
        )
        if rendered.strip()
    ]
    return "\n\n".join(blocks)


def save_featured_image(
    post: dict, output_path: Path, config: dict[str, str]
) -> Path | None:
    image = post.get("attributes", {}).get("image")
    if not isinstance(image, dict):
        return None
    image_url = image.get("large_url") or image.get("url") or image.get("thumb_url")
    if not isinstance(image_url, str) or not image_url:
        return None

    request = Request(
        image_url,
        headers={
            "Referer": config["profile_url"],
            "User-Agent": config["user_agent"],
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            image_data = response.read()
            content_type = response.headers.get_content_type()
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(
            f"Could not download featured image for Patreon post {post.get('id')}: "
            f"{exc}"
        ) from exc

    if not content_type.startswith("image/"):
        raise RuntimeError(
            f"Patreon returned non-image content for featured image on post "
            f"{post.get('id')}: {content_type}"
        )
    extension = mimetypes.guess_extension(content_type) or ".img"
    if extension == ".jpe":
        extension = ".jpg"
    post_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(post.get("id", "")))
    if not post_id:
        raise RuntimeError("Cannot save featured image for a post without an ID.")

    image_directory = output_path.parent / f"{output_path.stem}_images"
    image_directory.mkdir(parents=True, exist_ok=True)
    image_path = image_directory / f"{post_id}{extension}"
    image_path.write_bytes(image_data)
    return image_path


def format_post(
    post: dict,
    config: dict[str, str],
    output_path: Path,
    featured_images: dict[str, Path] | None = None,
) -> str:
    attributes = post.get("attributes", {})
    published_at = attributes.get("published_at")
    if published_at:
        try:
            published = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
            date = published.strftime("%B %d, %Y").replace(" 0", " ")
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid published_at value for Patreon post {post.get('id')}: "
                f"{published_at}"
            ) from exc
    else:
        date = "Date unavailable"

    post_id = str(post.get("id", ""))
    url = attributes.get("url") or (
        f"{config['platform_url'].rstrip('/')}/{config['creator_slug']}/posts/{post_id}"
    )
    body = render_post_body(post)
    saved_image = save_featured_image(post, output_path, config)
    if saved_image and featured_images is not None and post_id:
        featured_images[post_id] = saved_image
    featured_image_path = (
        Path(os.path.relpath(saved_image, start=output_path.parent)).as_posix()
        if saved_image
        else None
    )
    image_markdown = (
        f"\n\n![Featured image]({featured_image_path})" if featured_image_path else ""
    )
    return f"## {date}\n\n[Patreon quip]({url}){image_markdown}\n\n{body}"


def collect_new_posts(
    posts: list[dict], known_ids: set[str]
) -> tuple[list[dict], str | None]:
    new_posts = []
    seen_ids = set()
    for post in posts:
        post_id = str(post.get("id", ""))
        if post_id in known_ids:
            return new_posts, post_id
        if post_id and post_id not in seen_ids:
            new_posts.append(post)
            seen_ids.add(post_id)
    return new_posts, None


def collect_discord_posts(
    posts: list[dict], start_date: date, seen_ids: set[str]
) -> list[dict]:
    eligible_posts = []
    for post in posts:
        post_id = str(post.get("id", ""))
        post_date = published_date(post)
        if (
            post_id
            and post_id not in seen_ids
            and post_date is not None
            and post_date >= start_date
        ):
            eligible_posts.append(post)
            seen_ids.add(post_id)
    return eligible_posts


def page_is_before_start_date(posts: list[dict], start_date: date) -> bool:
    dates = [published_date(post) for post in posts]
    return bool(dates) and all(
        post_date is not None and post_date < start_date for post_date in dates
    )


def insert_entries(markdown: str, entries: str) -> str:
    first_entry = re.search(r"(?m)^## ", markdown)
    if first_entry:
        return (
            markdown[: first_entry.start()]
            + entries
            + "\n\n"
            + markdown[first_entry.start() :]
        )
    return markdown.rstrip() + "\n\n" + entries + "\n"


def scrape(output_path: Path, config: dict[str, str]) -> int:
    discord = discord_webhook(config)
    webhook_url = discord[0] if discord else None
    discord_start_date = discord[1] if discord else None
    flickr_enabled = flickr_configured(config)
    if discord:
        print(
            "Discord export enabled; inclusive start date: "
            f"{discord_start_date.isoformat()}. Webhook URL is not displayed."
        )
    else:
        print(
            "Discord export disabled: discord_public_webhook is empty in "
            f"{CONFIG_PATH}."
        )
    if flickr_enabled:
        print(
            "Flickr export enabled; new quips will be uploaded publicly to "
            f"photoset {config['flickr_photoset_id']}."
        )
    else:
        print(
            "Flickr export disabled: Flickr API/OAuth credentials and photoset "
            "ID are not configured."
        )
    flickr_image_paths = {}
    discord_posts = []
    discord_seen_ids = set()
    if output_path.exists() and not output_path.is_file():
        raise RuntimeError(f"Archive path is not a file: {output_path}")
    if output_path.is_file():
        markdown = output_path.read_text(encoding="utf-8")
    else:
        markdown = ""
    archive_pattern = config["archive_filename_template"].replace("{year}", "*")
    archive_paths = set(CONFIG_PATH.parent.glob(archive_pattern))
    archive_paths.add(output_path)
    known_ids = set()
    for archive_path in archive_paths:
        if archive_path.is_file():
            known_ids.update(
                saved_post_ids(archive_path.read_text(encoding="utf-8"), config)
            )

    payload = fetch_json("", initial_feed_params(config), config)
    sections = payload.get("data", [])
    if not sections:
        raise RuntimeError("Patreon returned no Quips feed section.")

    feed_posts = get_feed_posts(payload)
    discord_scanned_posts = len(feed_posts)
    discord_undated_count = sum(
        published_date(post) is None for post in feed_posts
    )
    new_posts, stop_id = collect_new_posts(feed_posts, known_ids)
    known_ids.update(str(post["id"]) for post in new_posts)
    if discord_start_date:
        discord_posts.extend(
            collect_discord_posts(feed_posts, discord_start_date, discord_seen_ids)
        )
    cursor = (
        sections[0].get("attributes", {})
        .get("footer", {})
        .get("pagination", {})
        .get("cursor")
    )
    if discord_start_date and page_is_before_start_date(
        feed_posts, discord_start_date
    ):
        cursor = None
    while cursor and (not stop_id or discord_start_date):
        params = page_feed_params(config)
        params["page[cursor]"] = cursor
        page = fetch_json("/section_feed", params, config)
        page_posts = get_feed_posts(page)
        if not page_posts:
            break
        discord_scanned_posts += len(page_posts)
        discord_undated_count += sum(
            published_date(post) is None for post in page_posts
        )

        if discord_start_date:
            discord_posts.extend(
                collect_discord_posts(
                    page_posts, discord_start_date, discord_seen_ids
                )
            )
            if not stop_id:
                page_new_posts, stop_id = collect_new_posts(page_posts, known_ids)
                new_posts.extend(page_new_posts)
                known_ids.update(str(post["id"]) for post in page_new_posts)
            reached_start_date = page_is_before_start_date(
                page_posts, discord_start_date
            )
        else:
            page_new_posts, stop_id = collect_new_posts(page_posts, known_ids)
            new_posts.extend(page_new_posts)
            known_ids.update(str(post["id"]) for post in page_new_posts)
            reached_start_date = False

        if reached_start_date:
            break
        new_cursor = next_cursor(page)
        if new_cursor == cursor:
            raise RuntimeError("Patreon returned the same pagination cursor twice.")
        cursor = new_cursor

    if not new_posts:
        if not markdown:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                archive_header(config)
                + datetime.now().strftime("%B %d, %Y").replace(" 0", " ")
                + ARCHIVE_FOOTER,
                encoding="utf-8",
            )
            print(f"Created empty quip archive at {output_path}; no quips were found.")
        else:
            print("No new quips found; the newest feed entry is already in the archive.")
            if flickr_enabled:
                print(
                    "Flickr export skipped: no new quips were found to upload."
                )
    else:
        entries = "\n\n".join(
            format_post(post, config, output_path, flickr_image_paths)
            for post in new_posts
        )
        if flickr_enabled:
            flickr_count = export_flickr_posts(
                new_posts, flickr_image_paths, config
            )
            print(
                f"Flickr export completed: added {flickr_count} photo(s) to "
                f"photoset {config['flickr_photoset_id']}."
            )
        collected_date = datetime.now().strftime("%B %d, %Y").replace(" 0", " ")
        if not markdown:
            updated = (
                archive_header(config)
                + collected_date
                + ARCHIVE_FOOTER
                + entries
                + "\n"
            )
        else:
            updated = re.sub(
                r"^(Public quips from .+?, collected )[^.]+(\. Entries are listed newest first;.*)$",
                lambda match: match.group(1) + collected_date + match.group(2),
                markdown,
                count=1,
                flags=re.MULTILINE,
            )
            updated = insert_entries(updated, entries)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(updated, encoding="utf-8")
        print(f"Saved {len(new_posts)} new quip(s) to {output_path}.")
        if stop_id:
            print(f"Stopped at previously saved quip {stop_id}.")
        else:
            print("Reached the end of the available Quips feed.")

    if webhook_url:
        print(
            f"Discord cutoff scan: {discord_scanned_posts} feed post(s) scanned; "
            f"{len(discord_posts)} met the start date."
        )
        if discord_undated_count:
            print(
                f"Discord export skipped {discord_undated_count} feed post(s) "
                "with no publication date."
            )
        flickr_links = None
        if flickr_enabled:
            flickr_links = flickr_exported_links(discord_posts, config)
            ready_count = len(flickr_links)
            print(
                f"Discord/Flickr coordination: {ready_count} quip(s) have a "
                "completed Flickr upload; the rest will not be sent to Discord."
            )
        exported_count = export_discord_posts(
            discord_posts, webhook_url, config, flickr_links
        )
        if exported_count:
            print(f"Discord export completed: sent {exported_count} quip(s).")
        else:
            print(
                "Discord export completed: no unexported quips found on or "
                "after the configured start date."
            )
    return len(new_posts)


def archive_header(config: dict[str, str]) -> str:
    return (
        "# Patreon Quips\n\n"
        f"Public quips from [{config['creator_name']}'s Patreon Quips page]"
        f"({config['profile_url']}), collected "
    )


def default_output_path(config: dict[str, str], year: int | None = None) -> Path:
    archive_year = datetime.now().year if year is None else year
    archive_name = config["archive_filename_template"].format(year=archive_year)
    return CONFIG_PATH.with_name(archive_name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="Markdown archive to update (overrides the configured default).",
    )
    args = parser.parse_args()
    try:
        config = load_config()
        output_path = args.output or default_output_path(config)
        scrape(output_path, config)
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
