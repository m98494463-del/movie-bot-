import unittest
from types import SimpleNamespace

from bot import bot as movie_bot


class ReviewFallbackTests(unittest.TestCase):
    def test_reviews_fall_back_to_unfiltered_language(self):
        client = movie_bot.TMDbClient("test-key")
        seen_languages = []

        def fake_get(path, params=None, use_cache=True):
            self.assertEqual("/movie/123/reviews", path)
            language = params["language"]
            seen_languages.append(language)
            if language == "en-US":
                return {"results": []}
            if language is None:
                return {"results": [{"author": "A", "content": "A review"}]}
            return {"results": []}

        client._get = fake_get
        result = client.get_movie_reviews(123)

        self.assertEqual(2, len(seen_languages))
        self.assertEqual(["en-US", None], seen_languages)
        self.assertEqual("A", result[0]["author"])

    def test_empty_reviews_are_reported_as_empty_list(self):
        client = movie_bot.TMDbClient("test-key")
        seen_languages = []

        def fake_get(path, params=None, use_cache=True):
            seen_languages.append(params["language"])
            return {"results": []}

        client._get = fake_get
        self.assertEqual([], client.get_movie_reviews(456))
        self.assertEqual(["en-US", None, "fa-IR"], seen_languages)


class NavigationAndActionTests(unittest.TestCase):
    def test_trending_and_mood_are_first_menu_row(self):
        keyboard = movie_bot.main_menu_keyboard()
        first_row = keyboard.inline_keyboard[0]
        callbacks = [button.callback_data for button in first_row]
        self.assertEqual(["menu:trending", "menu:mood"], callbacks)

    def test_movie_card_has_large_review_and_similar_buttons_first(self):
        keyboard = movie_bot.movie_actions_keyboard(
            movie_id=321,
            is_favorite=False,
            is_watchlist=False,
            user_rating=None,
            trailer_url="https://youtube.com/watch?v=test",
        )
        self.assertEqual(
            ["reviews:321", "similar:321"],
            [button.callback_data for button in keyboard.inline_keyboard[0]],
        )
        self.assertEqual("https://youtube.com/watch?v=test", keyboard.inline_keyboard[1][0].url)

    def test_bottom_navigation_is_persistent(self):
        keyboard = movie_bot.navigation_keyboard()
        self.assertTrue(keyboard.is_persistent)
        self.assertTrue(keyboard.resize_keyboard)

    def test_title_is_extracted_from_movie_card_caption(self):
        message = SimpleNamespace(caption="🎬 Dune: Part Two (2024)\n⭐ 8.3/10", text=None)
        self.assertEqual("Dune: Part Two", movie_bot._title_from_movie_message(message, 101))



class ScreenLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_callback_text_edits_existing_screen_and_tracks_message(self):
        class FakeQuery:
            def __init__(self):
                self.data = "menu:home"
                self.message = SimpleNamespace(chat_id=10, message_id=20)
                self.edited = None
            async def edit_message_text(self, text, **kwargs):
                self.edited = (text, kwargs)
                return SimpleNamespace(message_id=20)
        class FakeBot:
            async def send_message(self, **kwargs):
                raise AssertionError("Should edit the current screen")
        query = FakeQuery()
        context = SimpleNamespace(user_data={}, bot=FakeBot())
        await movie_bot._replace_callback_text(query, context, "Screen B", reply_markup=None)
        self.assertEqual(("Screen B", {"reply_markup": None}), query.edited)
        self.assertEqual(20, context.user_data["active_screen_message_id"])

    async def test_callback_text_replaces_media_message_when_edit_is_impossible(self):
        from telegram.error import BadRequest
        class FakeMessage:
            chat_id = 10
            def __init__(self):
                self.deleted = False
            async def delete(self):
                self.deleted = True
        class FakeQuery:
            data = "menu:home"
            def __init__(self):
                self.message = FakeMessage()
            async def edit_message_text(self, text, **kwargs):
                raise BadRequest("There is no text in the message to edit")
        class FakeBot:
            async def send_message(self, **kwargs):
                self.sent = kwargs
                return SimpleNamespace(message_id=21)
        query = FakeQuery()
        bot = FakeBot()
        context = SimpleNamespace(user_data={}, bot=bot)
        await movie_bot._replace_callback_text(query, context, "Next screen")
        self.assertTrue(query.message.deleted)
        self.assertEqual("Next screen", bot.sent["text"])
        self.assertEqual(21, context.user_data["active_screen_message_id"])

    async def test_saved_list_page_edits_existing_message_instead_of_replying(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as folder:
            db = movie_bot.Database(Path(folder) / "screen-test.sqlite3")
            db.upsert_user(10, None)
            db.add_favorite(10, 123, "Example Film")
            query = SimpleNamespace(
                edit_message_text=AsyncMock(return_value=SimpleNamespace(message_id=30)),
                message=SimpleNamespace(chat_id=10, reply_text=AsyncMock()),
            )
            context = SimpleNamespace(
                bot_data={"db": db},
                user_data={"list_type": "favorites", "list_page": 0},
                bot=SimpleNamespace(),
            )
            await movie_bot._render_paginated_list(query.message, context, 10, query=query)
            query.edit_message_text.assert_awaited_once()
            query.message.reply_text.assert_not_awaited()

class CommandScreenLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_replacing_screen_deletes_previous_and_remembers_new(self):
        from unittest.mock import AsyncMock
        sent_message = SimpleNamespace(message_id=16)
        message = SimpleNamespace(chat_id=10, reply_text=AsyncMock(return_value=sent_message))
        bot = SimpleNamespace(delete_message=AsyncMock())
        context = SimpleNamespace(user_data={"active_screen_message_id":15},bot=bot)
        result = await movie_bot._reply_replacing_screen(message,context,"New screen")
        bot.delete_message.assert_awaited_once_with(chat_id=10,message_id=15)
        message.reply_text.assert_awaited_once_with("New screen")
        self.assertEqual(16,result.message_id)
        self.assertEqual(16,context.user_data["active_screen_message_id"])

    async def test_document_replacing_screen_deletes_previous_and_remembers_document(self):
        from unittest.mock import AsyncMock
        sent_document = SimpleNamespace(message_id=22)
        message = SimpleNamespace(chat_id=10,reply_document=AsyncMock(return_value=sent_document))
        bot = SimpleNamespace(delete_message=AsyncMock())
        context = SimpleNamespace(user_data={"active_screen_message_id":21},bot=bot)
        result = await movie_bot._document_replacing_screen(message,context,b"csv",filename="list.csv")
        bot.delete_message.assert_awaited_once_with(chat_id=10,message_id=21)
        message.reply_document.assert_awaited_once_with(document=b"csv",filename="list.csv")
        self.assertEqual(22,result.message_id)
        self.assertEqual(22,context.user_data["active_screen_message_id"])

class FamilyAndDiscoveryTests(unittest.TestCase):
    def test_random_by_rating_uses_tmdb_parameter_name(self):
        client = movie_bot.TMDbClient("test-key")
        captured = {}
        def fake_get(path, params=None, use_cache=True):
            captured["path"] = path
            captured["params"] = params
            return {"results": [{"id": 123}]}
        client._get = fake_get
        result = client.get_random_by_rating("7.5")
        self.assertEqual(123, result["id"])
        self.assertEqual("7.5", captured["params"]["vote_average.gte"])
        self.assertNotIn("vote_average_gte", captured["params"])

    def test_tv_external_id_uses_tv_link(self):
        rendered = movie_bot._format_external_ids({"id": 99}, "anime_tv")
        self.assertIn("themoviedb.org/tv/99", rendered)
        self.assertNotIn("themoviedb.org/movie/99", rendered)

    def test_menu_navigation_resets_stale_interaction_modes(self):
        user_data = {"awaiting_broadcast": True, "awaiting_person_search": True}
        movie_bot._reset_pending_interaction_state(user_data, "home")
        self.assertNotIn("awaiting_broadcast", user_data)
        self.assertNotIn("awaiting_person_search", user_data)

    def test_person_menu_preserves_person_search_mode_until_requested(self):
        user_data = {"awaiting_broadcast": True, "awaiting_person_search": True}
        movie_bot._reset_pending_interaction_state(user_data, "person")
        self.assertNotIn("awaiting_broadcast", user_data)
        self.assertTrue(user_data["awaiting_person_search"])

    def test_family_mode_persists_in_user_settings(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            db = movie_bot.Database(Path(folder) / "test.sqlite3")
            defaults = db.get_user_settings(12345)
            self.assertEqual(0, defaults["family_mode"])
            db.update_user_settings(12345, family_mode=1)
            self.assertEqual(1, db.get_user_settings(12345)["family_mode"])

    def test_movie_family_rating_accepts_german_fsk_zero_and_six_only(self):
        self.assertTrue(movie_bot._has_family_movie_rating([
            {"iso_3166_1": "DE", "release_dates": [{"certification": "6"}]}
        ]))
        self.assertTrue(movie_bot._has_family_movie_rating([
            {"iso_3166_1": "DE", "release_dates": [{"certification": "0"}]}
        ]))
        self.assertFalse(movie_bot._has_family_movie_rating([
            {"iso_3166_1": "DE", "release_dates": [{"certification": "12"}]}
        ]))
        self.assertFalse(movie_bot._has_family_movie_rating([]))

    def test_tv_family_rating_uses_explicit_child_ratings(self):
        self.assertTrue(movie_bot._has_family_tv_rating([
            {"iso_3166_1": "DE", "rating": "6"}
        ]))
        self.assertTrue(movie_bot._has_family_tv_rating([
            {"iso_3166_1": "US", "rating": "TV-PG"}
        ]))
        self.assertFalse(movie_bot._has_family_tv_rating([
            {"iso_3166_1": "US", "rating": "TV-MA"}
        ]))
        self.assertFalse(movie_bot._has_family_tv_rating([]))

    def test_family_movie_discovery_uses_german_fsk_limit(self):
        client = movie_bot.TMDbClient("test-key")
        captured = {}
        def fake_get(path, params=None, use_cache=True):
            captured["path"] = path
            captured["params"] = params
            return {"results": [{"id": 99}]}
        client._get = fake_get
        result = client.get_random_movie(family_mode=True)
        self.assertEqual(99, result["id"])
        self.assertEqual("/discover/movie", captured["path"])
        self.assertEqual("DE", captured["params"]["certification_country"])
        self.assertEqual("6", captured["params"]["certification.lte"])
        self.assertEqual("false", captured["params"]["include_adult"])

    def test_anime_discovery_uses_tv_endpoint_and_japanese_language(self):
        client = movie_bot.TMDbClient("test-key")
        captured = {}
        def fake_get(path, params=None, use_cache=True):
            captured["path"] = path
            captured["params"] = params
            return {"results": [{"id": 42, "name": "Anime series"}]}
        client._get = fake_get
        client.filter_family_tv = lambda results: results
        result = client.get_random_anime("16,10759", family_mode=True)
        self.assertEqual("Anime series", result["name"])
        self.assertEqual("/discover/tv", captured["path"])
        self.assertEqual("ja", captured["params"]["with_original_language"])
        self.assertEqual("16,10759", captured["params"]["with_genres"])

    def test_anime_genre_menu_and_quiz_offer_multiple_options(self):
        anime_keyboard = movie_bot.anime_genres_keyboard()
        callbacks = [button.callback_data for row in anime_keyboard.inline_keyboard for button in row]
        self.assertIn("animegenre:16", callbacks)
        self.assertIn("animegenre:16,10751", callbacks)
        self.assertGreaterEqual(len(movie_bot.ANIME_GENRES), 8)
        options = [
            {"id": 1, "title": "One"}, {"id": 2, "title": "Two"},
            {"id": 3, "title": "Three"}, {"id": 4, "title": "Four"},
        ]
        quiz = movie_bot.quiz_keyboard(3, options)
        quiz_callbacks = [
            button.callback_data for row in quiz.inline_keyboard for button in row
            if button.callback_data and button.callback_data.startswith("quiz:")
        ]
        self.assertEqual(4, len(quiz_callbacks))
        self.assertTrue(all(value.startswith("quiz:3:") for value in quiz_callbacks))

    def test_reviews_prefer_persian_translation_when_present(self):
        rendered = movie_bot.format_review({
            "author": "A Reviewer",
            "content": "Original English review.",
            "translated_content": "این نقد به فارسی ترجمه شده است.",
        })
        self.assertIn("ترجمه فارسی", rendered)
        self.assertIn("این نقد به فارسی ترجمه شده است.", rendered)
        self.assertNotIn("Original English review.", rendered)

    def test_age_rating_labels_are_persian_and_region_aware(self):
        movie_label = movie_bot._format_certification([
            {"iso_3166_1": "DE", "release_dates": [{"certification": "6"}]}
        ])
        tv_label = movie_bot._format_tv_certification([
            {"iso_3166_1": "DE", "rating": "6"}
        ])
        self.assertIn("FSK 6", movie_label)
        self.assertIn("۶+", tv_label)



    def test_series_genre_menu_is_broad_and_random_series_option_exists(self):
        keyboard = movie_bot.series_genres_keyboard()
        callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
        self.assertIn("tvgenre:10759", callbacks)
        self.assertIn("tvgenre:10751", callbacks)
        self.assertIn("menu:tv_random", callbacks)
        self.assertGreaterEqual(len(movie_bot.TV_GENRES), 14)

    def test_tv_genre_discovery_filters_for_family_rating_when_requested(self):
        client = movie_bot.TMDbClient("test-key")
        captured = {}
        def fake_get(path, params=None, use_cache=True):
            captured["path"] = path
            captured["params"] = params
            return {"results": [{"id": 77, "name": "Family show"}]}
        client._get = fake_get
        client.filter_family_tv = lambda results: results
        result = client.get_random_tv_by_genre("10751", family_mode=True)
        self.assertEqual("Family show", result["name"])
        self.assertEqual("/discover/tv", captured["path"])
        self.assertEqual("10751", captured["params"]["with_genres"])

if __name__ == "__main__":
    unittest.main()
