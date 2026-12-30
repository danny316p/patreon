import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).with_name("scrape_patreon_quips.py")
SPEC = importlib.util.spec_from_file_location("scrape_patreon_quips_flickr", SCRIPT_PATH)
scraper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scraper)


def make_post(post_id: str = "42") -> dict:
    return {
        "id": post_id,
        "attributes": {
            "title": "A quip title",
            "url": f"https://www.patreon.com/creator/posts/{post_id}",
            "content_json_string": json.dumps(
                {
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "Quip text"}],
                        }
                    ],
                }
            ),
        },
    }


class FlickrExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.config = {
            "creator_slug": "creator",
            "platform_url": "https://www.patreon.com",
            "flickr_api_key": "api-key",
            "flickr_api_secret": "api-secret",
            "flickr_oauth_token": "oauth-token",
            "flickr_oauth_token_secret": "oauth-secret",
            "flickr_photoset_id": "721234567890",
        }
        self.state_path = Path(self.temp_dir.name) / "flickr-state.json"
        state_patch = patch.object(scraper, "FLICKR_STATE_PATH", self.state_path)
        state_patch.start()
        self.addCleanup(state_patch.stop)

    def test_flickr_config_requires_all_credentials_and_numeric_set(self) -> None:
        config_path = Path(self.temp_dir.name) / "patreon_config.json"
        required_config = {
            "campaign_id": "123",
            "creator_name": "Creator",
            "creator_slug": "creator",
            "platform_url": "https://www.patreon.com",
            "profile_url": "https://www.patreon.com/cw/creator/quips",
            "user_agent": "test-agent",
            "archive_filename_template": "Patreon_Quips_{year}.md",
            "flickr_api_key": "api-key",
        }
        config_path.write_text(json.dumps(required_config), encoding="utf-8")
        config_path_patch = patch.object(scraper, "CONFIG_PATH", config_path)
        config_path_patch.start()
        self.addCleanup(config_path_patch.stop)
        with self.assertRaisesRegex(RuntimeError, "requires all"):
            scraper.load_config()

    def test_oauth_signature_excludes_binary_photo_parameter(self) -> None:
        parameters = {"api_key": "api-key", "title": "A quip"}
        with_photo = {**parameters, "photo": "ignored file contents"}
        self.assertEqual(
            scraper.flickr_signature(
                "POST", scraper.FLICKR_UPLOAD_URL, parameters, self.config
            ),
            scraper.flickr_signature(
                "POST", scraper.FLICKR_UPLOAD_URL, with_photo, self.config
            ),
        )

    def test_upload_sends_public_image_and_quip_description(self) -> None:
        image_path = Path(self.temp_dir.name) / "featured.jpg"
        image_path.write_bytes(b"fake image bytes")
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return b'<rsp stat="ok"><photoid>777</photoid></rsp>'

        def fake_urlopen(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return Response()

        with patch.object(scraper, "urlopen", side_effect=fake_urlopen):
            photo_id = scraper.flickr_upload_photo(
                image_path, make_post(), self.config
            )

        body = captured["request"].data
        self.assertEqual(photo_id, "777")
        self.assertEqual(captured["timeout"], 60)
        self.assertIn(b'name="is_public"\r\n\r\n1', body)
        self.assertIn(b"name=\"description\"", body)
        self.assertIn(b"Quip text", body)
        self.assertIn(b"https://www.patreon.com/creator/posts/42", body)
        self.assertIn(b'name="photo"', body)

    def test_photo_is_added_to_configured_photoset(self) -> None:
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return b'{"stat":"ok"}'

        def fake_urlopen(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return Response()

        with patch.object(scraper, "urlopen", side_effect=fake_urlopen):
            scraper.flickr_add_to_photoset("777", "42", self.config)

        request = captured["request"]
        payload = parse_qs(request.data.decode("ascii"))
        self.assertEqual(request.full_url, scraper.FLICKR_API_URL)
        self.assertEqual(captured["timeout"], 30)
        self.assertEqual(payload["method"], ["flickr.photosets.addPhoto"])
        self.assertEqual(payload["photoset_id"], [self.config["flickr_photoset_id"]])
        self.assertEqual(payload["photo_id"], ["777"])
        self.assertIn("oauth_signature", payload)

    def test_successful_upload_is_not_repeated(self) -> None:
        image_path = Path(self.temp_dir.name) / "featured.jpg"
        image_path.write_bytes(b"fake image bytes")
        with (
            patch.object(scraper, "flickr_upload_photo", return_value="777") as upload,
            patch.object(scraper, "flickr_add_to_photoset") as add_photo,
        ):
            self.assertEqual(
                scraper.export_flickr_posts(
                    [make_post()], {"42": image_path}, self.config
                ),
                1,
            )
            self.assertEqual(
                scraper.export_flickr_posts(
                    [make_post()], {"42": image_path}, self.config
                ),
                0,
            )
        upload.assert_called_once()
        add_photo.assert_called_once_with("777", "42", self.config)

    def test_pending_photo_is_added_to_set_without_reupload(self) -> None:
        image_path = Path(self.temp_dir.name) / "featured.jpg"
        image_path.write_bytes(b"fake image bytes")
        state = scraper.load_flickr_state(self.config)
        destination = scraper.flickr_state_for_destination(self.config, state)
        destination["uploaded"]["42"] = "777"
        scraper.save_flickr_state(self.config, state)
        with (
            patch.object(scraper, "flickr_upload_photo") as upload,
            patch.object(scraper, "flickr_add_to_photoset") as add_photo,
        ):
            result = scraper.export_flickr_posts(
                [make_post()], {"42": image_path}, self.config
            )
        self.assertEqual(result, 1)
        upload.assert_not_called()
        add_photo.assert_called_once_with("777", "42", self.config)


if __name__ == "__main__":
    unittest.main()
