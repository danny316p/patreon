#!/usr/bin/env python3
"""Collect and summarize stores listed in the LEGO Store Directory.

Usage:
    python3 lego_stores/scrape_stores.py
    python3 lego_stores/scrape_stores.py --store-url https://www.lego.com/en-us/stores/store/5th-avenue
    python3 lego_stores/scrape_stores.py --limit 5 --output stores.md
    python3 lego_stores/scrape_stores.py --cache-only --output stores.md
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import venv
from collections.abc import Callable
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse


DIRECTORY_URL = "https://www.lego.com/en-us/stores/directory"
LEGO_HOST = "www.lego.com"
USER_AGENT = "Mozilla/5.0 (compatible; LegoStoreDirectory/1.0)"
REQUEST_TIMEOUT = 30
NON_STORE_ROUTES = {"directory", "events"}
CACHE_VERSION = 1
DEFAULT_CACHE_PATH = Path(__file__).with_name("store_cache.json")
VENV_PATH = Path(__file__).with_name(".venv")


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV_PATH / "Scripts" / "python.exe"
    return VENV_PATH / "bin" / "python"


def _has_playwright(python: Path) -> bool:
    result = subprocess.run(
        [str(python), "-c", "import playwright"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def _chromium_executable(python: Path) -> Path:
    result = subprocess.run(
        [
            str(python),
            "-c",
            "from playwright.sync_api import sync_playwright; "
            "p = sync_playwright().start(); "
            "print(p.chromium.executable_path); p.stop()",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(result.stdout.strip())


def _install_chromium(python: Path) -> None:
    try:
        subprocess.run(
            [str(python), "-m", "playwright", "install", "chromium"],
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "Could not install Chromium. Check your internet connection and "
            "try running this script again."
        ) from exc


def prepare_runtime() -> None:
    """Create an isolated environment and install Playwright/Chromium as needed."""
    if importlib.util.find_spec("playwright") is not None:
        python = Path(sys.executable)
    else:
        python = _venv_python()
        if not python.exists():
            print(
                f"Creating an isolated Python environment at {VENV_PATH}...",
                file=sys.stderr,
            )
            try:
                venv.create(VENV_PATH, with_pip=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                raise RuntimeError(
                    "Could not create the Python environment. On Ubuntu/WSL, "
                    "install venv support with `sudo apt install python3-venv`."
                ) from exc

        if not _has_playwright(python):
            print("Installing scraper dependencies...", file=sys.stderr)
            try:
                subprocess.run(
                    [
                        str(python),
                        "-m",
                        "pip",
                        "install",
                        "-r",
                        str(Path(__file__).with_name("requirements.txt")),
                    ],
                    check=True,
                )
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(
                    "Could not install Python dependencies. Check your internet "
                    "connection and try running this script again."
                ) from exc

    try:
        chromium = _chromium_executable(python)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(
            "Could not verify the Playwright installation. Try running this "
            "script again."
        ) from exc
    if not chromium.is_file():
        print("Installing headless Chromium...", file=sys.stderr)
        _install_chromium(python)

    if python.resolve() != Path(sys.executable).resolve():
        os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])


class PageParser(HTMLParser):
    """Collect links, visible text, metadata, headings, and JSON-LD blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.text: list[str] = []
        self.headings: list[str] = []
        self.addresses: list[str] = []
        self.phones: list[str] = []
        self.meta: dict[str, str] = {}
        self.json_ld: list[str] = []
        self._active_link: list[str] | None = None
        self._active_heading: list[str] | None = None
        self._active_address: list[str] | None = None
        self._script_type = ""
        self._script_content: list[str] | None = None
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): value or "" for key, value in attrs}
        if tag in {"script", "style", "noscript"}:
            if tag == "script" and attributes.get("type", "").lower() == "application/ld+json":
                self._script_type = "application/ld+json"
                self._script_content = []
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "meta":
            key = attributes.get("property") or attributes.get("name")
            value = attributes.get("content", "")
            if key and value:
                self.meta[key.lower()] = value.strip()
        elif tag == "address":
            self._active_address = []
        elif tag == "a" and attributes.get("href"):
            self._active_link = [attributes["href"], ""]
        elif tag in {"h1", "h2"}:
            self._active_heading = [tag, ""]

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1
            if tag == "script":
                if self._script_type and self._script_content is not None:
                    self.json_ld.append("".join(self._script_content))
                self._script_type = ""
                self._script_content = None
            return
        if self._skip_depth:
            return
        if tag == "address" and self._active_address is not None:
            address = clean_text(" ".join(self._active_address))
            if address:
                self.addresses.append(address)
            self._active_address = None
        elif tag == "a" and self._active_link is not None:
            href, label = self._active_link
            self.links.append((href, clean_text(label)))
            if href.lower().startswith("tel:"):
                self.phones.append(href[4:])
            self._active_link = None
        elif tag in {"h1", "h2"} and self._active_heading is not None:
            heading_tag, value = self._active_heading
            if heading_tag == tag and clean_text(value):
                self.headings.append(clean_text(value))
                self._active_heading = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            if self._script_content is not None:
                self._script_content.append(data)
            return
        value = clean_text(data)
        if value:
            self.text.append(value)
            if self._active_address is not None:
                self._active_address.append(value)
            if self._active_link is not None:
                self._active_link[1] += " " + value
            if self._active_heading is not None:
                self._active_heading[1] += " " + value


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


class BrowserFetcher:
    """Fetch rendered pages in one reusable headless Chromium browser."""

    def __init__(self) -> None:
        self._playwright = None
        self._browser = None
        self._page = None
        self._playwright_error = None
        self._playwright_timeout = None

    def __enter__(self) -> BrowserFetcher:
        return self

    def __exit__(self, *_: object) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()

    def _start(self) -> None:
        try:
            from playwright.sync_api import (
                Error as PlaywrightError,
                TimeoutError as PlaywrightTimeoutError,
                sync_playwright,
            )
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is required. Install dependencies with "
                "`python3 -m pip install -r lego_stores/requirements.txt`, or run "
                "this script directly to set up an isolated environment."
            ) from exc

        self._playwright_error = PlaywrightError
        self._playwright_timeout = PlaywrightTimeoutError
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=True)
        except PlaywrightError as exc:
            self._playwright.stop()
            self._playwright = None
            raise RuntimeError(
                "Could not start headless Chromium. On Ubuntu/WSL, install its "
                f"system libraries with `sudo {sys.executable} -m playwright "
                "install-deps chromium`."
            ) from exc
        self._page = self._browser.new_page(user_agent=USER_AGENT)

    def fetch(self, url: str) -> str:
        if self._page is None:
            self._start()
        try:
            self._page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=REQUEST_TIMEOUT * 1000,
            )
            if url == DIRECTORY_URL:
                self._page.wait_for_function(
                    """() => {
                        const link = document.querySelector(
                            'a[data-test^="store-link-"]'
                        );
                        return Boolean(
                            window.next &&
                            window.next.router &&
                            link &&
                            Object.keys(link).some((key) =>
                                key.startsWith("__reactProps")
                            )
                        );
                    }""",
                    timeout=20_000,
                )
            else:
                try:
                    self._page.wait_for_load_state(
                        "networkidle",
                        timeout=10_000,
                    )
                except self._playwright_timeout:
                    pass
            return self._page.content()
        except self._playwright_error as exc:
            raise RuntimeError(f"Could not load {url} in Chromium: {exc}") from exc

    def directory_store_links(self) -> list[tuple[str, str]]:
        if self._page is None:
            raise RuntimeError("Load the LEGO store directory before reading links.")
        links = self._page.evaluate(
            """() => {
                const router = window.next && window.next.router;
                if (!router || typeof router.push !== "function") return [];
                const originalPush = router.push;
                const routes = [];
                router.push = (route) => {
                    routes.push(route);
                    return Promise.resolve(false);
                };
                try {
                    return Array.from(
                        document.querySelectorAll('a[data-test^="store-link-"]')
                    ).flatMap((element) => {
                        const propsKey = Object.keys(element).find((key) =>
                            key.startsWith("__reactProps")
                        );
                        const onClick = propsKey && element[propsKey].onClick;
                        if (typeof onClick !== "function") return [];
                        const routeIndex = routes.length;
                        onClick();
                        const route = routes[routeIndex];
                        const urlKey = route && route.query && route.query.urlKey;
                        if (!urlKey) return [];
                        const locale =
                            (route.query && route.query.locale) || "en-us";
                        return [{
                            url: `https://www.lego.com/${locale}/stores/store/${urlKey}`,
                            label: element.textContent.trim()
                        }];
                    });
                } finally {
                    router.push = originalPush;
                }
            }"""
        )
        return [
            (str(item["url"]), clean_text(str(item["label"])))
            for item in links
            if isinstance(item, dict) and item.get("url") and item.get("label")
        ]


def is_store_url(url: str, base_url: str = DIRECTORY_URL) -> bool:
    parsed = urlparse(urljoin(base_url, url))
    path_parts = [part for part in parsed.path.rstrip("/").split("/") if part]
    return (
        parsed.scheme == "https"
        and parsed.hostname == LEGO_HOST
        and len(path_parts) == 4
        and path_parts[:3] == ["en-us", "stores", "store"]
        and path_parts[3].lower() not in NON_STORE_ROUTES
    )


def store_links(html: str, base_url: str = DIRECTORY_URL) -> list[tuple[str, str]]:
    parser = PageParser()
    parser.feed(html)
    found: dict[str, str] = {}
    for href, label in parser.links:
        parsed = urlparse(urljoin(base_url, href))
        absolute_url = parsed._replace(query="", fragment="").geturl()
        if is_store_url(absolute_url, base_url):
            found.setdefault(absolute_url, label)
    return list(found.items())


def find_store_data(value: object) -> dict | None:
    if isinstance(value, list):
        for item in value:
            result = find_store_data(item)
            if result:
                return result
    elif isinstance(value, dict):
        types = value.get("@type", [])
        if isinstance(types, str):
            types = [types]
        if any(
            isinstance(item, str)
            and item.rsplit("/", 1)[-1].lower()
            in {"store", "retailstore", "localbusiness"}
            for item in types
        ):
            return value
        graph = value.get("@graph")
        if graph:
            return find_store_data(graph)
    return None


def address_text(address: object) -> str | None:
    if isinstance(address, str):
        return clean_text(address) or None
    if not isinstance(address, dict):
        return None
    parts = [
        address.get("streetAddress"),
        address.get("addressLocality"),
        address.get("addressRegion"),
        address.get("postalCode"),
    ]
    return ", ".join(clean_text(str(part)) for part in parts if part) or None


US_STATE_CODES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
COUNTRY_ALIASES = {
    "us": {"us", "usa", "united states", "united states of america"},
    "usa": {"us", "usa", "united states", "united states of america"},
    "united states": {"us", "usa", "united states", "united states of america"},
    "united states of america": {
        "us", "usa", "united states", "united states of america"
    },
    "ca": {"ca", "can", "canada"},
    "can": {"ca", "can", "canada"},
    "canada": {"ca", "can", "canada"},
}


def address_value(address: object, key: str) -> str | None:
    if not isinstance(address, dict):
        return None
    value = address.get(key)
    if isinstance(value, dict):
        value = value.get("name") or value.get("alternateName") or value.get("@id")
        if isinstance(value, str) and "://" in value:
            value = urlparse(value).path.rstrip("/").rsplit("/", 1)[-1]
    return clean_text(str(value)) if value else None


def store_matches_location(
    store: dict[str, object],
    country: str | None = None,
    state: str | None = None,
) -> bool:
    if country:
        actual_country = str(store.get("country") or "").casefold()
        expected_countries = COUNTRY_ALIASES.get(country.strip().casefold())
        if expected_countries:
            if actual_country not in expected_countries:
                return False
        elif actual_country != country.strip().casefold():
            return False
    if state:
        actual_state = str(store.get("state") or "").strip()
        expected_state = state.strip()
        expected_state = US_STATE_CODES.get(expected_state.upper(), expected_state)
        actual_state = US_STATE_CODES.get(actual_state.upper(), actual_state)
        if actual_state.casefold() != expected_state.casefold():
            return False
    return True


DAY_ORDER = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def format_time(value: object) -> str:
    raw = str(value).strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", raw)
    if not match:
        return raw
    hour, minute = int(match.group(1)), int(match.group(2))
    suffix = "AM" if hour < 12 else "PM"
    display_hour = hour % 12 or 12
    return f"{display_hour}:{minute:02d} {suffix}" if minute else f"{display_hour} {suffix}"


def format_day_group(days: list[str]) -> str:
    if len(days) == 1:
        return days[0]
    return f"{days[0]} – {days[-1]}"


def format_visible_hours(value: str) -> str:
    value = clean_text(value)
    time_pattern = re.compile(
        r"\b(\d{1,2}):(\d{2})(?:\s*(AM|PM))?\b",
        flags=re.IGNORECASE,
    )

    def replace_time(match: re.Match[str]) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2))
        suffix = match.group(3)
        if suffix:
            display_hour = hour % 12 or 12
            suffix = suffix.upper()
        else:
            suffix = "AM" if hour < 12 else "PM"
            display_hour = hour % 12 or 12
        return (
            f"{display_hour}:{minute:02d} {suffix}"
            if minute
            else f"{display_hour} {suffix}"
        )

    value = time_pattern.sub(replace_time, value)
    return re.sub(
        r"(?<=[\dM])\s*-\s*(?=\d)",
        " – ",
        value,
        flags=re.IGNORECASE,
    )


def opening_hours_text(store: dict) -> list[str]:
    hours = store.get("openingHours")
    if isinstance(hours, str):
        return [format_visible_hours(hours)]
    if isinstance(hours, list):
        return [format_visible_hours(str(item)) for item in hours if item]
    specifications = store.get("openingHoursSpecification")
    if not isinstance(specifications, list):
        specifications = [specifications] if specifications else []
    by_hours: dict[tuple[str, str], set[str]] = {}
    unscheduled = []
    for item in specifications:
        if not isinstance(item, dict):
            continue
        days = item.get("dayOfWeek", [])
        if isinstance(days, str):
            days = [days]
        day_names = [
            str(day).rsplit("/", 1)[-1]
            for day in days
            if str(day).rsplit("/", 1)[-1] in DAY_ORDER
        ]
        opens, closes = item.get("opens"), item.get("closes")
        if opens and closes:
            period = (format_time(opens), format_time(closes))
            if day_names:
                by_hours.setdefault(period, set()).update(day_names)
            else:
                unscheduled.append(f"{period[0]} – {period[1]}")

    result = []
    for (opens, closes), day_set in by_hours.items():
        ordered_days = [day for day in DAY_ORDER if day in day_set]
        groups: list[list[str]] = []
        for day in ordered_days:
            if groups and DAY_ORDER.index(day) == DAY_ORDER.index(groups[-1][-1]) + 1:
                groups[-1].append(day)
            else:
                groups.append([day])
        for group in groups:
            result.append(f"{format_day_group(group)}: {opens} – {closes}")
    return result + unscheduled


def extract_store(html: str, url: str, directory_label: str = "") -> dict[str, object]:
    parser = PageParser()
    parser.feed(html)

    store = None
    for block in parser.json_ld:
        try:
            store = find_store_data(json.loads(block))
        except json.JSONDecodeError:
            continue
        if store:
            break

    title = parser.headings[0] if parser.headings else ""
    name = (
        (store or {}).get("name")
        or parser.meta.get("og:title")
        or title
        or directory_label
        or url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
    )
    address = address_text((store or {}).get("address")) or (
        parser.addresses[0] if parser.addresses else None
    )
    structured_address = (store or {}).get("address")
    phone = (store or {}).get("telephone") or (
        parser.phones[0] if parser.phones else None
    )
    hours = opening_hours_text(store or {})
    if not hours:
        hours = [
            format_visible_hours(text)
            for text in parser.text
            if re.search(r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\b.*\b\d{1,2}:\d{2}\b", text)
        ]

    return {
        "name": clean_text(str(name)),
        "url": url,
        "address": address,
        "country": address_value(structured_address, "addressCountry"),
        "state": address_value(structured_address, "addressRegion"),
        "phone": clean_text(str(phone)) if phone else None,
        "hours": hours,
    }


def render_store(store: dict[str, object]) -> str:
    facts = [f"**{store['name']}**"]
    if store["address"]:
        facts.append(str(store["address"]))
    if store["phone"]:
        facts.append(str(store["phone"]))
    lines = [" ".join(facts)]
    hours = store["hours"]
    if hours:
        lines.append(" ".join(hours))
    return "\n".join(lines)


def empty_cache() -> dict[str, object]:
    return {
        "version": CACHE_VERSION,
        "updated_at": None,
        "directory": None,
        "store_pages": {},
    }


def load_cache(cache_path: Path) -> dict[str, object]:
    if not cache_path.exists():
        return empty_cache()
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Cache file is not valid JSON: {cache_path}") from exc
    if (
        not isinstance(cache, dict)
        or cache.get("version") != CACHE_VERSION
        or not isinstance(cache.get("store_pages"), dict)
    ):
        raise RuntimeError(
            f"Unsupported or invalid cache file: {cache_path}. "
            "Use --refresh to create a new cache."
        )
    return cache


def save_cache(cache_path: Path, cache: dict[str, object]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache["updated_at"] = datetime.now(timezone.utc).isoformat()
    temporary_path = cache_path.with_name(cache_path.name + ".tmp")
    try:
        temporary_path.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary_path, cache_path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def collect_stores(
    store_url: str | None = None,
    limit: int | None = None,
    delay: float = 0.5,
    directory_html: str | None = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
    refresh: bool = False,
    cache_only: bool = False,
    progress: Callable[[str], None] | None = None,
    country: str | None = None,
    state: str | None = None,
) -> list[dict[str, object]]:
    def report(message: str) -> None:
        if progress is not None:
            progress(message)

    cache = load_cache(cache_path)
    store_pages = cache["store_pages"]
    if not isinstance(store_pages, dict):
        raise RuntimeError(f"Invalid store-page cache in {cache_path}")

    stores = []
    fetched_any = False
    with BrowserFetcher() as browser:
        if store_url:
            if not is_store_url(store_url):
                raise RuntimeError(f"Not a LEGO US store page URL: {store_url}")
            urls = [(urljoin(DIRECTORY_URL, store_url), "")]
        else:
            directory = cache.get("directory")
            if directory_html is not None:
                report("Reading store links from the supplied directory HTML.")
                html = directory_html
                urls = store_links(html)
                cache["directory"] = {
                    "url": DIRECTORY_URL,
                    "html": html,
                    "store_urls": [
                        {"url": url, "label": label} for url, label in urls
                    ],
                }
                save_cache(cache_path, cache)
            elif not refresh and isinstance(directory, dict) and isinstance(
                directory.get("html"), str
            ):
                html = directory["html"]
                cached_urls = directory.get("store_urls")
                if isinstance(cached_urls, list):
                    urls = [
                        (item["url"], item.get("label", ""))
                        for item in cached_urls
                        if isinstance(item, dict)
                        and isinstance(item.get("url"), str)
                        and is_store_url(item["url"])
                    ]
                else:
                    urls = store_links(html)
                if not urls and not cache_only:
                    report("Refreshing the JavaScript-rendered store directory...")
                    html = browser.fetch(DIRECTORY_URL)
                    urls = browser.directory_store_links()
                    if not urls:
                        urls = store_links(html)
                    cache["directory"] = {
                        "url": DIRECTORY_URL,
                        "html": html,
                        "store_urls": [
                            {"url": url, "label": label} for url, label in urls
                        ],
                    }
                    save_cache(cache_path, cache)
                elif urls:
                    report("Loaded the store directory from cache.")
            elif cache_only:
                raise RuntimeError(
                    f"Directory page is not cached (cache: {cache_path}); run once "
                    "without --cache-only to fetch it."
                )
            else:
                report("Loading the JavaScript-rendered store directory...")
                html = browser.fetch(DIRECTORY_URL)
                urls = browser.directory_store_links()
                if not urls:
                    urls = store_links(html)
                cache["directory"] = {
                    "url": DIRECTORY_URL,
                    "html": html,
                    "store_urls": [
                        {"url": url, "label": label} for url, label in urls
                    ],
                }
                save_cache(cache_path, cache)
            if not urls:
                raise RuntimeError(
                    "No store links were found in the directory. Check that the "
                    "JavaScript-rendered directory loaded correctly, or provide "
                    "directory HTML containing store-page links with --input."
                )
            report(f"Found {len(urls)} store link(s).")
        available_count = len(urls)
        filtering = bool(country or state)
        if limit is not None and not filtering:
            urls = urls[:limit]
            if limit < available_count:
                report(
                    f"Processing {len(urls)} of {available_count} store(s) "
                    "because of --limit."
                )
        elif store_url:
            report("Processing 1 store.")
        elif filtering and limit is not None:
            report(
                f"Searching {len(urls)} store(s) for location matches, "
                f"up to {limit} result(s)."
            )
        elif filtering:
            report(f"Filtering {len(urls)} store(s) by location.")
        else:
            report(f"Processing {len(urls)} store(s).")

        matched_stores = []
        for index, (url, label) in enumerate(urls, start=1):
            store_name = (
                label
                or url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()
            )
            page = None if refresh else store_pages.get(url)
            if not isinstance(page, dict) or not isinstance(page.get("html"), str):
                if cache_only:
                    raise RuntimeError(
                        f"Store page is not cached: {url} (cache: {cache_path})"
                    )
                report(f"Store {index}/{len(urls)}: downloading {store_name}...")
                if fetched_any:
                    time.sleep(delay)
                page = {"label": label, "html": browser.fetch(url)}
                store_pages[url] = page
                save_cache(cache_path, cache)
                fetched_any = True
            else:
                report(f"Store {index}/{len(urls)}: using cached {store_name}.")
            store = extract_store(
                page["html"], url, str(page.get("label") or label)
            )
            if store_matches_location(store, country=country, state=state):
                if filtering:
                    matched_stores.append(store)
                    report(
                        f"Location match {len(matched_stores)}: {store['name']}."
                    )
                if filtering and limit is not None and len(matched_stores) >= limit:
                    break
                if not filtering:
                    stores.append(store)
        if filtering:
            stores = matched_stores
    report(f"Finished processing {len(stores)} store(s).")
    return stores


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--store-url",
        help="Scrape one LEGO US store page instead of every directory link.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        help="Use a saved directory HTML file instead of fetching the directory.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help=(
            "Scrape at most this many directory entries; with --country or "
            "--state, return up to this many matching stores."
        ),
    )
    parser.add_argument(
        "--country",
        help="Keep stores in this country (case-insensitive; e.g. US or Canada).",
    )
    parser.add_argument(
        "--state",
        help="Keep stores in this state/province (case-insensitive; e.g. NY or Ontario).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds to wait between store-page requests (default: 0.5).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the Markdown summaries to this file (default: stdout).",
    )
    parser.add_argument(
        "--cache-file",
        type=Path,
        default=DEFAULT_CACHE_PATH,
        help=f"Raw-page cache file (default: {DEFAULT_CACHE_PATH}).",
    )
    parser.add_argument(
        "--cache-only",
        action="store_true",
        help="Use cached pages only; fail if any required page is not cached.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Fetch the directory and selected store pages again, replacing the cache.",
    )
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.delay < 0:
        parser.error("--delay cannot be negative")
    if args.store_url and args.input:
        parser.error("--store-url and --input cannot be used together")
    if args.cache_only and args.refresh:
        parser.error("--cache-only and --refresh cannot be used together")

    try:
        if not args.cache_only:
            print("Preparing scraper and browser...", file=sys.stderr, flush=True)
            prepare_runtime()
        else:
            print(
                "Using cached pages only; network access is disabled.",
                file=sys.stderr,
                flush=True,
            )
        directory_html = (
            args.input.read_text(encoding="utf-8") if args.input else None
        )
        stores = collect_stores(
            store_url=args.store_url,
            limit=args.limit,
            delay=args.delay,
            directory_html=directory_html,
            cache_path=args.cache_file,
            refresh=args.refresh,
            cache_only=args.cache_only,
            progress=lambda message: print(message, file=sys.stderr, flush=True),
            country=args.country,
            state=args.state,
        )
        markdown = "\n\n".join(render_store(store) for store in stores) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(markdown, encoding="utf-8")
            print(f"Saved summaries for {len(stores)} store(s) to {args.output}.")
        else:
            print(markdown, end="")
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
