import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scrape_stores import (
    collect_stores,
    extract_store,
    is_store_url,
    opening_hours_text,
    render_store,
    store_links,
)


class StoreDirectoryTests(unittest.TestCase):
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
        self.assertEqual(
            render_store(store),
            "**LEGO Store Example** 1 Brick Road, New York, NY, 10001 "
            "+1-555-0100\n\nMonday – Tuesday: 10 AM – 8 PM",
        )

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
            "Toronto, M6A 3A1 437-782-8770\n\n"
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
            with patch(
                "scrape_stores.fetch_page",
                side_effect=[directory_html, store_html],
            ) as fetch:
                first_export = collect_stores(
                    cache_path=cache_path,
                    delay=0,
                )
                self.assertEqual(fetch.call_count, 2)

            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cache["directory"]["html"], directory_html)
            self.assertEqual(
                cache["store_pages"][
                    "https://www.lego.com/en-us/stores/store/example"
                ]["html"],
                store_html,
            )

            with patch(
                "scrape_stores.fetch_page",
                side_effect=AssertionError("cache-only export made a request"),
            ):
                cached_export = collect_stores(
                    cache_path=cache_path,
                    cache_only=True,
                )

        self.assertEqual(cached_export, first_export)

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
            with patch(
                "scrape_stores.fetch_page",
                side_effect=AssertionError("cache-only export made a request"),
            ):
                with self.assertRaisesRegex(RuntimeError, "Store page is not cached"):
                    collect_stores(cache_path=cache_path, cache_only=True)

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
            with patch(
                "scrape_stores.fetch_page",
                side_effect=[directory_html, updated_page],
            ) as fetch:
                stores = collect_stores(
                    cache_path=cache_path,
                    refresh=True,
                    delay=0,
                )

            self.assertEqual(fetch.call_count, 2)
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
