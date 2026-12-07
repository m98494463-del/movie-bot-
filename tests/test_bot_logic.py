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
        message = SimpleNamespace(caption="🎬 Dune: Part Two (2024)\\n⭐ 8.3/10", text=None)
        self.assertEqual("Dune: Part Two", movie_bot._title_from_movie_message(message, 101))


if __name__ == "__main__":
    unittest.main()
