import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scrape_stores import (
    BrowserFetcher,
    collect_stores,
    extract_store,
    is_store_url,
    opening_hours_text,
    prepare_runtime,
    render_store,
    store_links,
    store_matches_location,
)


def mock_browser(responses):
    browser = MagicMock(spec=BrowserFetcher)
    browser.__enter__.return_value = browser
    browser.fetch.side_effect = responses
    browser.directory_store_links.return_value = []
    return browser


class StoreDirectoryTests(unittest.TestCase):
    def test_missing_playwright_bootstraps_venv_and_restarts_with_it(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            python = Path(temporary_directory) / "bin" / "python"
            browser = Path(temporary_directory) / "chromium"
            command_results = [
                subprocess.CompletedProcess([], 1),
                subprocess.CompletedProcess([], 0),
                subprocess.CompletedProcess([], 0, stdout=str(browser)),
                subprocess.CompletedProcess([], 0),
            ]

            with (
                patch("scrape_stores.importlib.util.find_spec", return_value=None),
                patch("scrape_stores._venv_python", return_value=python),
                patch("scrape_stores.venv.create") as create_venv,
                patch(
                    "scrape_stores.subprocess.run",
                    side_effect=command_results,
                ) as run,
                patch("scrape_stores.os.execv") as execv,
            ):
                prepare_runtime()

            create_venv.assert_called_once()
            commands = [call.args[0] for call in run.call_args_list]
            self.assertIn("-r", commands[1])
            self.assertEqual(commands[3][-2:], ["install", "chromium"])
            execv.assert_called_once()

    def test_store_links_only_returns_store_pages_once(self):
        html = """
        <a href="/en-us/stores/directory">Directory</a>
        <a href="/en-us/stores/store/5th-avenue">Fifth Avenue</a>
        <a href="https://www.lego.com/en-us/stores/store/5th-avenue">Fifth Avenue duplicate</a>
        <a href="/en-us/stores/events">Events</a>
        <a href="https://example.com/en-us/stores/fake">Fake</a>
        """

        self.assertEqual(
            store_links(html),
            [
                (
                    "https://www.lego.com/en-us/stores/store/5th-avenue",
                    "Fifth Avenue",
                )
            ],
        )
        self.assertTrue(
            is_store_url("https://www.lego.com/en-us/stores/store/5th-avenue")
        )
        self.assertFalse(is_store_url("https://www.lego.com/en-us/stores/new-york"))

    def test_extract_store_reads_json_ld_details_and_meta_description(self):
        html = """
        <html>
          <head>
            <script type="application/ld+json">
              {"@type":"RetailStore","name":"LEGO Store Example",
               "telephone":"+1-555-0100",
               "address":{"@type":"PostalAddress","streetAddress":"1 Brick Road",
                 "addressLocality":"New York","addressRegion":"NY","postalCode":"10001",
                 "addressCountry":"US"},
               "openingHoursSpecification":[{"dayOfWeek":["Monday","Tuesday"],
                 "opens":"10:00","closes":"20:00"}]}
            </script>
          </head>
          <body><h1>Example store</h1></body>
        </html>
        """

        store = extract_store(html, "https://www.lego.com/en-us/stores/store/example")

        self.assertEqual(store["name"], "LEGO Store Example")
        self.assertEqual(
            store["address"], "1 Brick Road, New York, NY, 10001"
        )
        self.assertEqual(store["phone"], "+1-555-0100")
        self.assertEqual(store["hours"], ["Monday – Tuesday: 10 AM – 8 PM"])
        self.assertEqual(store["country"], "US")
        self.assertEqual(store["state"], "NY")
        self.assertEqual(
            render_store(store),
            "**LEGO Store Example** 1 Brick Road, New York, NY, 10001 "
            "+1-555-0100\nMonday – Tuesday: 10 AM – 8 PM",
        )

    def test_country_and_state_filters_match_common_codes_and_names(self):
        store = {
            "country": "United States",
            "state": "NY",
        }

        self.assertTrue(store_matches_location(store, country="US", state="New York"))
        self.assertTrue(store_matches_location(store, country="United States", state="ny"))
        self.assertFalse(store_matches_location(store, country="Canada"))
        self.assertFalse(store_matches_location(store, state="Ontario"))

    def test_location_filters_return_matching_stores_and_limit_matches(self):
        directory_html = """
        <a href="/en-us/stores/store/toronto">Toronto</a>
        <a href="/en-us/stores/store/new-york">New York</a>
        <a href="/en-us/stores/store/california">California</a>
        """
        toronto_html = """
        <script type="application/ld+json">
        {"@type":"Store","name":"Toronto","address":{
          "addressCountry":"CA","addressRegion":"ON"}}
        </script>
        """
        new_york_html = """
        <script type="application/ld+json">
        {"@type":"Store","name":"New York","address":{
          "addressCountry":"US","addressRegion":"NY"}}
        </script>
        """
        california_html = """
        <script type="application/ld+json">
        {"@type":"Store","name":"California","address":{
          "addressCountry":"US","addressRegion":"CA"}}
        </script>
        """

        with tempfile.TemporaryDirectory() as temporary_directory:
            browser = mock_browser(
                [directory_html, toronto_html, new_york_html, california_html]
            )
            with patch("scrape_stores.BrowserFetcher", return_value=browser):
                stores = collect_stores(
                    cache_path=Path(temporary_directory) / "cache.json",
                    country="US",
                    state="NY",
                    limit=1,
                    delay=0,
                )

        self.assertEqual([store["name"] for store in stores], ["New York"])
        self.assertEqual(browser.fetch.call_count, 3)

    def test_render_store_matches_compact_directory_style(self):
        store = {
            "name": "Yorkdale",
            "address": "1 Yorkdale Rd, Unit 55, Yorkdale Shopping Centre, Toronto, M6A 3A1",
            "phone": "437-782-8770",
            "hours": [
                "Monday – Saturday: 10 AM – 9 PM",
                "Sunday: 11 AM – 7 PM",
            ],
        }

        self.assertEqual(
            render_store(store),
            "**Yorkdale** 1 Yorkdale Rd, Unit 55, Yorkdale Shopping Centre, "
            "Toronto, M6A 3A1 437-782-8770\n"
            "Monday – Saturday: 10 AM – 9 PM Sunday: 11 AM – 7 PM",
        )

    def test_opening_hours_group_adjacent_days_with_matching_times(self):
        self.assertEqual(
            opening_hours_text(
                {
                    "openingHoursSpecification": [
                        {
                            "dayOfWeek": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
                            "opens": "10:00",
                            "closes": "21:00",
                        },
                        {
                            "dayOfWeek": ["Sunday"],
                            "opens": "11:00",
                            "closes": "19:00",
                        },
                    ]
                }
            ),
            ["Monday – Saturday: 10 AM – 9 PM", "Sunday: 11 AM – 7 PM"],
        )

    def test_opening_hours_string_formats_time_range(self):
        self.assertEqual(
            opening_hours_text(
                {"openingHours": ["Monday 10:00 - 20:00", "Sunday 11:00 - 18:00"]}
            ),
            ["Monday 10 AM – 8 PM", "Sunday 11 AM – 6 PM"],
        )

    def test_extract_store_falls_back_to_heading_and_directory_label(self):
        html = "<html><body><h1>Page heading</h1></body></html>"
        store = extract_store(
            html,
            "https://www.lego.com/en-us/stores/store/example",
            "Directory label",
        )
        self.assertEqual(store["name"], "Page heading")

        without_heading = extract_store(
            "<html><body></body></html>",
            "https://www.lego.com/en-us/stores/store/example",
            "Directory label",
        )
        self.assertEqual(without_heading["name"], "Directory label")

    def test_extract_store_falls_back_to_address_and_phone_elements(self):
        html = """
        <html><body>
          <h1>Example store</h1>
          <address>1 Brick Road<br>New York, NY 10001</address>
          <a href="tel:+1-555-0100">Call the store</a>
        </body></html>
        """

        store = extract_store(html, "https://www.lego.com/en-us/stores/store/example")

        self.assertEqual(store["address"], "1 Brick Road New York, NY 10001")
        self.assertEqual(store["phone"], "+1-555-0100")

    def test_cached_raw_pages_can_be_reexported_without_network_requests(self):
        directory_html = '<a href="/en-us/stores/store/example">Example store</a>'
        store_html = """
        <html><body>
          <h1>Example store</h1>
          <address>1 Brick Road</address>
          <a href="tel:+1-555-0100">Call</a>
        </body></html>
        """

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache_path = Path(temporary_directory) / "store_cache.json"
            browser = mock_browser([directory_html, store_html])
            progress_messages = []
            with patch(
                "scrape_stores.BrowserFetcher",
                return_value=browser,
            ):
                first_export = collect_stores(
                    cache_path=cache_path,
                    delay=0,
                    progress=progress_messages.append,
                )
                self.assertEqual(browser.fetch.call_count, 2)

            self.assertIn("Found 1 store link(s).", progress_messages)
            self.assertIn("Store 1/1: downloading Example store...", progress_messages)
            self.assertEqual(progress_messages[-1], "Finished processing 1 store(s).")

            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cache["directory"]["html"], directory_html)
            self.assertEqual(
                cache["store_pages"][
                    "https://www.lego.com/en-us/stores/store/example"
                ]["html"],
                store_html,
            )

            browser = mock_browser([])
            cached_progress = []
            with patch("scrape_stores.BrowserFetcher", return_value=browser):
                cached_export = collect_stores(
                    cache_path=cache_path,
                    cache_only=True,
                    progress=cached_progress.append,
                )

        self.assertEqual(cached_export, first_export)
        self.assertIn("Loaded the store directory from cache.", cached_progress)
        self.assertIn("Store 1/1: using cached Example store.", cached_progress)
        self.assertEqual(cached_progress[-1], "Finished processing 1 store(s).")
        browser.fetch.assert_not_called()

    def test_javascript_directory_routes_are_saved_for_offline_exports(self):
        directory_html = "<html><body>JavaScript-rendered directory</body></html>"
        store_html = """
        <html><body>
          <h1>LEGO Store Fifth Avenue</h1>
          <address>636 Fifth Avenue, New York, NY 10020</address>
          <a href="tel:+1-929-493-3074">Call</a>
        </body></html>
        """
        store_url = "https://www.lego.com/en-us/stores/store/5th-avenue"

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache_path = Path(temporary_directory) / "store_cache.json"
            browser = mock_browser([directory_html, store_html])
            browser.directory_store_links.return_value = [
                (store_url, "LEGO Store New York - Fifth Avenue")
            ]
            with patch("scrape_stores.BrowserFetcher", return_value=browser):
                stores = collect_stores(cache_path=cache_path, limit=1, delay=0)

            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                cache["directory"]["store_urls"],
                [{"url": store_url, "label": "LEGO Store New York - Fifth Avenue"}],
            )
            self.assertEqual(stores[0]["url"], store_url)

            offline_browser = mock_browser([])
            with patch(
                "scrape_stores.BrowserFetcher",
                return_value=offline_browser,
            ):
                offline_stores = collect_stores(
                    cache_path=cache_path,
                    cache_only=True,
                )

        self.assertEqual(offline_stores, stores)
        offline_browser.fetch.assert_not_called()
        offline_browser.directory_store_links.assert_not_called()

    def test_cache_only_fails_instead_of_fetching_missing_store_pages(self):
        directory_html = '<a href="/en-us/stores/store/example">Example store</a>'

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache_path = Path(temporary_directory) / "store_cache.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "directory": {
                            "url": "https://www.lego.com/en-us/stores/directory",
                            "html": directory_html,
                        },
                        "store_pages": {},
                    }
                ),
                encoding="utf-8",
            )
            browser = mock_browser([])
            with patch("scrape_stores.BrowserFetcher", return_value=browser):
                with self.assertRaisesRegex(RuntimeError, "Store page is not cached"):
                    collect_stores(cache_path=cache_path, cache_only=True)
            browser.fetch.assert_not_called()

    def test_refresh_updates_selected_pages_without_dropping_other_cache(self):
        directory_html = '<a href="/en-us/stores/store/example">Example store</a>'
        old_page = {
            "label": "Old label",
            "html": "<html><body><h1>Old</h1></body></html>",
        }

        with tempfile.TemporaryDirectory() as temporary_directory:
            cache_path = Path(temporary_directory) / "store_cache.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "directory": {
                            "url": "https://www.lego.com/en-us/stores/directory",
                            "html": directory_html,
                        },
                        "store_pages": {
                            "https://www.lego.com/en-us/stores/store/example": old_page,
                            "https://www.lego.com/en-us/stores/store/other": old_page,
                        },
                    }
                ),
                encoding="utf-8",
            )
            updated_page = "<html><body><h1>Updated</h1></body></html>"
            browser = mock_browser([directory_html, updated_page])
            with patch(
                "scrape_stores.BrowserFetcher",
                return_value=browser,
            ):
                stores = collect_stores(
                    cache_path=cache_path,
                    refresh=True,
                    delay=0,
                )

            self.assertEqual(browser.fetch.call_count, 2)
            self.assertEqual(stores[0]["name"], "Updated")
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                cache["store_pages"][
                    "https://www.lego.com/en-us/stores/store/other"
                ],
                old_page,
            )


if __name__ == "__main__":
    unittest.main()
