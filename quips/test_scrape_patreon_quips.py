import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).with_name("scrape_patreon_quips.py")
SPEC = importlib.util.spec_from_file_location("scrape_patreon_quips", SCRIPT_PATH)
scraper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scraper)


def make_post(post_id: str, published_at: str) -> dict:
    return {
        "id": post_id,
        "attributes": {
            "published_at": published_at,
            "url": f"https://www.patreon.com/creator/posts/{post_id}",
            "content_json_string": json.dumps(
                {
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": f"Quip {post_id}"}],
                        }
                    ],
                }
            ),
        },
    }


class DiscordExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.state_path = Path(self.temp_dir.name) / "discord-state.json"
        self.config = {
            "campaign_id": "123",
            "creator_name": "Creator",
            "creator_slug": "creator",
            "platform_url": "https://www.patreon.com",
            "profile_url": "https://www.patreon.com/cw/creator/quips",
            "user_agent": "test-agent",
            "archive_filename_template": "Patreon_Quips_{year}.md",
            "discord_start_date": "2026-12-01",
            "discord_public_webhook": "https://discord.com/api/webhooks/123/token",
        }
        self.webhook_url = "https://discord.com/api/webhooks/123/token"
        self.state_path_patch = patch.object(
            scraper, "DISCORD_STATE_PATH", self.state_path
        )
        self.state_path_patch.start()
        self.addCleanup(self.state_path_patch.stop)

    def test_webhook_requires_start_date(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "before enabling Discord export"):
            scraper.discord_webhook({**self.config, "discord_start_date": ""})

    def test_blank_webhook_reports_that_export_is_disabled(self) -> None:
        payload = {
            "data": [
                {
                    "attributes": {
                        "footer": {"pagination": {"cursor": None}}
                    }
                }
            ]
        }
        output = io.StringIO()
        with (
            patch.object(scraper, "fetch_json", return_value=payload),
            patch.object(scraper, "get_feed_posts", return_value=[]),
            redirect_stdout(output),
        ):
            scraper.scrape(
                Path(self.temp_dir.name) / "Patreon_Quips_2026.md",
                {**self.config, "discord_public_webhook": ""},
            )
        self.assertIn("Discord export disabled", output.getvalue())

    def test_date_filter_excludes_quips_before_start_date(self) -> None:
        posts = [
            make_post("new", "2026-12-02T12:00:00+00:00"),
            make_post("old", "2026-11-30T23:00:00+00:00"),
        ]
        seen_ids: set[str] = set()
        eligible = scraper.collect_discord_posts(
            posts, date(2026, 12, 1), seen_ids
        )
        self.assertEqual([post["id"] for post in eligible], ["new"])
        self.assertTrue(
            scraper.page_is_before_start_date([posts[1]], date(2026, 12, 1))
        )

    def test_export_state_prevents_reposting_successful_quips(self) -> None:
        posts = [make_post("1", "2026-12-02T12:00:00+00:00")]
        with patch.object(scraper, "send_discord_post") as send:
            self.assertEqual(
                scraper.export_discord_posts(posts, self.webhook_url, self.config), 1
            )
            self.assertEqual(
                scraper.export_discord_posts(posts, self.webhook_url, self.config), 0
            )
        send.assert_called_once()

    def test_rotated_token_for_same_webhook_keeps_export_history(self) -> None:
            exported = {"1"}
            scraper.save_discord_exported_ids(self.webhook_url, exported)
            rotated_url = "https://discord.com/api/webhooks/123/new-token"
            self.assertEqual(scraper.discord_exported_ids(rotated_url), exported)
            self.assertNotIn(self.webhook_url, self.state_path.read_text(encoding="utf-8"))

    def test_discord_request_includes_quip_and_disables_mentions(self) -> None:
            post = make_post("42", "2026-12-02T12:00:00+00:00")
            request_values = {}

            class Response:
                status = 204

                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return None

            def fake_urlopen(request, timeout):
                request_values["request"] = request
                request_values["timeout"] = timeout
                return Response()

            with patch.object(scraper, "urlopen", side_effect=fake_urlopen):
                scraper.send_discord_post(post, self.webhook_url, self.config)

            request = request_values["request"]
            payload = json.loads(request.data)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request_values["timeout"], 30)
            self.assertIn("Quip 42", payload["content"])
            self.assertIn(post["attributes"]["url"], payload["content"])
            self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_http_error_has_actionable_detail_without_webhook_secret(self) -> None:
        secret_url = "https://discord.com/api/webhooks/123/super-secret-token"
        error = HTTPError(
            secret_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"message":"Invalid Webhook Token","code":50027}'),
        )
        with patch.object(scraper, "urlopen", side_effect=error):
            with self.assertRaisesRegex(
                RuntimeError, "HTTP 401.*Invalid Webhook Token.*webhook token is invalid"
            ) as caught:
                scraper.send_discord_post(
                    make_post("42", "2026-12-02T12:00:00+00:00"),
                    secret_url,
                    self.config,
                )
        self.assertNotIn("super-secret-token", str(caught.exception))

    def test_archived_quips_are_checked_for_unsent_posts_after_cutoff(self) -> None:
        archive_path = Path(self.temp_dir.name) / "Patreon_Quips_2026.md"
        old_post = make_post("1", "2026-11-30T23:00:00+00:00")
        new_post = make_post("2", "2026-12-02T12:00:00+00:00")
        archive_path.write_text(
            "[Patreon quip]({})\n\n[Patreon quip]({})\n".format(
                old_post["attributes"]["url"], new_post["attributes"]["url"]
            ),
            encoding="utf-8",
        )
        payload = {
            "data": [
                {
                    "attributes": {
                        "footer": {"pagination": {"cursor": None}}
                    }
                }
            ]
        }
        exported_ids = []
        with (
            patch.object(scraper, "fetch_json", return_value=payload),
            patch.object(
                scraper, "get_feed_posts", return_value=[new_post, old_post]
            ),
            patch.object(
                scraper,
                "send_discord_post",
                side_effect=lambda post, *_: exported_ids.append(post["id"]),
            ),
        ):
            scraper.scrape(archive_path, self.config)

        self.assertEqual(exported_ids, ["2"])
        self.assertEqual(scraper.discord_exported_ids(self.webhook_url), {"2"})


if __name__ == "__main__":
    unittest.main()
