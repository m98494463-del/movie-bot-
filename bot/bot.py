"""
MovieBot — Vibe Edition
=====================================================

A production-ready, Persian-first Telegram movie discovery bot powered by TMDb.
Features: random picks, search (paginated), trending (movie/tv), top-rated,
now playing, upcoming, airing today, on the air, genres, collections,
TV shows, anime, favorites, watchlist, ratings, search history, inline mode,
mood-based picks, daily jobs, admin broadcast, person search, reviews,
watch providers, IMDb links, keywords, certifications, backdrops, share,
user stats, data export, advanced discover, and user settings.

--------------------------------------------------------------
SETUP
--------------------------------------------------------------
1) Install dependencies:
     pip install "python-telegram-bot[job-queue]==21.*" python-dotenv requests

2) Create a ".env" file next to this script with:
     BOT_TOKEN=your_telegram_bot_token
     TMDB_API_KEY=your_tmdb_api_key
     ADMIN_ID=123456789          # optional, your numeric Telegram ID

3) Run:
     python bot.py
"""

from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import os
import random
import sqlite3
import sys
import time
from collections import OrderedDict
from threading import RLock
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

import requests
from dotenv import load_dotenv

import sys
from pathlib import Path as _Path

sys.path.insert(0, str(_Path(__file__).resolve().parent))
try:
    import swipe
except ImportError:
    swipe = None  # type: ignore[assignment]
try:
    import post
except ImportError:
    post = None  # type: ignore[assignment]
from telegram import (
    WebAppInfo,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
    InlineQueryResultArticle,
    InputTextMessageContent,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

# =========================================================================
# 1. CONFIG
# =========================================================================

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
DATA_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)

DB_PATH = DATA_DIR / "movie_bot.db"
LOG_PATH = LOGS_DIR / "bot.log"

__version__ = "4.3.1"

BOT_USERNAME = ""


def add_bot_footer(text: str) -> str:
    """Append the live bot username to a user-facing post when available."""
    if not BOT_USERNAME:
        return text
    username = html.escape(BOT_USERNAME, quote=True)
    return f'{text.rstrip()}\n\n<a href="https://t.me/{username}">@{username}</a>'


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration, validated once at startup."""

    bot_token: str
    tmdb_api_key: str
    admin_id: Optional[int]

    @staticmethod
    def load() -> "Config":
        bot_token = os.getenv("BOT_TOKEN", "").strip()
        tmdb_api_key = os.getenv("TMDB_API_KEY", "").strip()
        admin_id_raw = os.getenv("ADMIN_ID", "").strip()

        missing = []
        if not bot_token:
            missing.append("BOT_TOKEN")
        if not tmdb_api_key:
            missing.append("TMDB_API_KEY")
        if missing:
            raise RuntimeError(
                f"Missing required environment variable(s): {', '.join(missing)}. "
                f"Create a .env file (see the header of this script)."
            )

        admin_id: Optional[int] = None
        if admin_id_raw:
            try:
                admin_id = int(admin_id_raw)
            except ValueError:
                raise RuntimeError("ADMIN_ID must be a numeric Telegram user ID.")

        return Config(
            bot_token=bot_token,
            tmdb_api_key=tmdb_api_key,
            admin_id=admin_id,
        )


# =========================================================================
# 2. LOGGING
# =========================================================================

def setup_logging() -> logging.Logger:
    from logging.handlers import RotatingFileHandler

    logger = logging.getLogger("movie_bot")
    logger.setLevel(logging.INFO)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)

    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    return logger


log = setup_logging()


# =========================================================================
# 3. DATABASE
# =========================================================================

class Database:
    """Repository over SQLite for users, favorites, watchlist, ratings,
    search history, and user settings."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    telegram_id INTEGER PRIMARY KEY,
                    username    TEXT,
                    joined_at   TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS favorites (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    movie_id    INTEGER NOT NULL,
                    title       TEXT NOT NULL,
                    added_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(telegram_id, movie_id),
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    movie_id    INTEGER NOT NULL,
                    title       TEXT NOT NULL,
                    added_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(telegram_id, movie_id),
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ratings (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    movie_id    INTEGER NOT NULL,
                    rating      INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 10),
                    rated_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(telegram_id, movie_id),
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_history (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    query       TEXT NOT NULL,
                    searched_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_settings (
                    telegram_id          INTEGER PRIMARY KEY,
                    language             TEXT DEFAULT 'fa',
                    daily_recommendation INTEGER DEFAULT 0,
                    adult_filter         INTEGER DEFAULT 1,
                    family_mode          INTEGER DEFAULT 0,
                    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
                )
                """
            )
            # user_settings already exists on the live deployment without
            # this column — CREATE TABLE IF NOT EXISTS above won't add it
            # to an existing table, so migrate it in explicitly.
            for migration in (
                "ALTER TABLE user_settings ADD COLUMN adult_filter INTEGER DEFAULT 1",
                "ALTER TABLE user_settings ADD COLUMN family_mode INTEGER DEFAULT 0",
            ):
                try:
                    conn.execute(migration)
                except sqlite3.OperationalError:
                    pass  # column already exists

    def upsert_user(self, telegram_id: int, username: Optional[str]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (telegram_id, username)
                VALUES (?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET username = excluded.username
                """,
                (telegram_id, username or ""),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_settings (telegram_id) VALUES (?)",
                (telegram_id,),
            )

    # --- Favorites ---
    def add_favorite(self, telegram_id: int, movie_id: int, title: str) -> bool:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO favorites (telegram_id, movie_id, title) VALUES (?, ?, ?)",
                    (telegram_id, movie_id, title),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def remove_favorite(self, telegram_id: int, movie_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM favorites WHERE telegram_id = ? AND movie_id = ?",
                (telegram_id, movie_id),
            )
            return cur.rowcount > 0

    def is_favorite(self, telegram_id: int, movie_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM favorites WHERE telegram_id = ? AND movie_id = ?",
                (telegram_id, movie_id),
            ).fetchone()
            return row is not None

    def list_favorites(self, telegram_id: int, limit: int = 10, offset: int = 0) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT movie_id, title FROM favorites WHERE telegram_id = ? ORDER BY added_at DESC LIMIT ? OFFSET ?",
                (telegram_id, limit, offset),
            ).fetchall()

    def count_favorites(self, telegram_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM favorites WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            return int(row["c"])

    # --- Watchlist ---
    def add_watchlist(self, telegram_id: int, movie_id: int, title: str) -> bool:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO watchlist (telegram_id, movie_id, title) VALUES (?, ?, ?)",
                    (telegram_id, movie_id, title),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def remove_watchlist(self, telegram_id: int, movie_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM watchlist WHERE telegram_id = ? AND movie_id = ?",
                (telegram_id, movie_id),
            )
            return cur.rowcount > 0

    def is_watchlist(self, telegram_id: int, movie_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM watchlist WHERE telegram_id = ? AND movie_id = ?",
                (telegram_id, movie_id),
            ).fetchone()
            return row is not None

    def list_watchlist(self, telegram_id: int, limit: int = 10, offset: int = 0) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT movie_id, title FROM watchlist WHERE telegram_id = ? ORDER BY added_at DESC LIMIT ? OFFSET ?",
                (telegram_id, limit, offset),
            ).fetchall()

    def count_watchlist(self, telegram_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM watchlist WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            return int(row["c"])

    # --- Ratings ---
    def add_rating(self, telegram_id: int, movie_id: int, rating: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ratings (telegram_id, movie_id, rating)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_id, movie_id) DO UPDATE SET rating = excluded.rating, rated_at = CURRENT_TIMESTAMP
                """,
                (telegram_id, movie_id, rating),
            )

    def get_rating(self, telegram_id: int, movie_id: int) -> Optional[int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT rating FROM ratings WHERE telegram_id = ? AND movie_id = ?",
                (telegram_id, movie_id),
            ).fetchone()
            return int(row["rating"]) if row else None

    def get_user_avg_rating(self, telegram_id: int) -> Optional[float]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT AVG(rating) AS avg FROM ratings WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            return float(row["avg"]) if row and row["avg"] else None

    def get_user_rating_count(self, telegram_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM ratings WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            return int(row["c"])

    # --- Search History ---
    def add_search_history(self, telegram_id: int, query: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO search_history (telegram_id, query) VALUES (?, ?)",
                (telegram_id, query),
            )
            conn.execute(
                """
                DELETE FROM search_history
                WHERE id NOT IN (
                    SELECT id FROM search_history WHERE telegram_id = ? ORDER BY searched_at DESC LIMIT 50
                ) AND telegram_id = ?
                """,
                (telegram_id, telegram_id),
            )

    def get_search_history(self, telegram_id: int, limit: int = 10) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT query, searched_at FROM search_history WHERE telegram_id = ? ORDER BY searched_at DESC LIMIT ?",
                (telegram_id, limit),
            ).fetchall()

    def clear_search_history(self, telegram_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM search_history WHERE telegram_id = ?", (telegram_id,))

    # --- User Settings ---
    def get_user_settings(self, telegram_id: int) -> sqlite3.Row:
        with self._connect() as conn:
            # Guarantees a row exists even if this is reached without going
            # through upsert_user first (e.g. /settings as someone's very
            # first message) — previously this could return None and crash
            # every settings screen silently. users comes first since
            # user_settings has a FOREIGN KEY on it (enforcement is ON).
            conn.execute(
                "INSERT OR IGNORE INTO users (telegram_id) VALUES (?)", (telegram_id,)
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_settings (telegram_id) VALUES (?)",
                (telegram_id,),
            )
            row = conn.execute(
                "SELECT language, daily_recommendation, adult_filter, family_mode FROM user_settings WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            return row

    def update_user_settings(self, telegram_id: int, **kwargs) -> None:
        allowed = {"language", "daily_recommendation", "adult_filter", "family_mode"}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return
        with self._connect() as conn:
            for col, val in updates.items():
                conn.execute(
                    f"UPDATE user_settings SET {col} = ? WHERE telegram_id = ?",
                    (val, telegram_id),
                )

    # --- Admin / Stats ---
    def user_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
            return int(row["c"])

    def get_all_user_ids(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT telegram_id FROM users").fetchall()
            return [int(r["telegram_id"]) for r in rows]

    def get_users_with_daily_enabled(self) -> list[int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT telegram_id FROM user_settings WHERE daily_recommendation = 1"
            ).fetchall()
            return [int(r["telegram_id"]) for r in rows]


# =========================================================================
# 4. CACHE
# =========================================================================

class SimpleCache:
    """Bounded, thread-safe TTL/LRU cache for TMDb responses."""

    def __init__(self, ttl_seconds: int = 300, max_entries: int = 512):
        self._ttl = max(1, int(ttl_seconds))
        self._max_entries = max(1, int(max_entries))
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = RLock()

    def _key(self, *parts: Any) -> str:
        return repr(parts)

    def get(self, *parts: Any) -> Any:
        key = self._key(*parts)
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            timestamp, data = entry
            if time.monotonic() - timestamp >= self._ttl:
                self._store.pop(key, None)
                return None
            self._store.move_to_end(key)
            return data

    def set(self, data: Any, *parts: Any) -> None:
        key = self._key(*parts)
        with self._lock:
            self._store[key] = (time.monotonic(), data)
            self._store.move_to_end(key)
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


# =========================================================================
# 5. TMDb CLIENT
# =========================================================================

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
TMDB_BACKDROP_BASE = "https://image.tmdb.org/t/p/w780"
REQUEST_TIMEOUT = 10
MAX_RETRIES = 2


class TMDbError(Exception):
    """Raised when TMDb cannot fulfill a request after retries."""


class TMDbClient:
    """Wrapper around TMDb REST API with retries, timeouts, and caching."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key
        self._session = requests.Session()
        self._cache = SimpleCache(ttl_seconds=300, max_entries=512)

    def close(self) -> None:
        """Close the requests connection pool during application shutdown."""
        self._session.close()

    def _get(self, path: str, params: Optional[dict[str, Any]] = None, use_cache: bool = True) -> dict[str, Any]:
        params = dict(params or {})
        params["api_key"] = self._api_key
        params.setdefault("language", "fa-IR")
        params.setdefault("include_adult", "false")

        if use_cache:
            cached = self._cache.get(path, sorted(params.items()))
            if cached is not None:
                return cached

        last_error: Optional[Exception] = None
        for attempt in range(1, MAX_RETRIES + 2):
            try:
                response = self._session.get(
                    f"{TMDB_BASE_URL}{path}", params=params, timeout=REQUEST_TIMEOUT
                )
                if response.status_code == 429:
                    last_error = requests.HTTPError("TMDb rate limit reached", response=response)
                    if attempt > MAX_RETRIES:
                        break
                    retry_after = response.headers.get("Retry-After", "")
                    try:
                        delay = min(max(float(retry_after), 0.5), 30.0)
                    except (TypeError, ValueError):
                        delay = min(0.75 * (2 ** (attempt - 1)), 8.0)
                    time.sleep(delay)
                    continue

                response.raise_for_status()
                data = response.json()
                if use_cache:
                    self._cache.set(data, path, sorted(params.items()))
                return data
            except requests.HTTPError as exc:
                last_error = exc
                status = exc.response.status_code if exc.response is not None else None
                if status is not None and status < 500 or attempt > MAX_RETRIES:
                    break
                time.sleep(min(0.5 * (2 ** (attempt - 1)), 8.0))
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                log.warning("TMDb request failed (attempt %s): %s", attempt, exc)
                if attempt > MAX_RETRIES:
                    break
                time.sleep(min(0.5 * (2 ** (attempt - 1)), 8.0))
        log.error("TMDb request to %s failed after %s attempts", path, MAX_RETRIES + 1)
        raise TMDbError(f"TMDb request to {path} failed after retries") from last_error

    def _with_overview_fallback(self, path: str, details: dict[str, Any]) -> dict[str, Any]:
        if not details.get("overview"):
            try:
                en_details = self._get(path, params={"language": "en-US"}, use_cache=False)
                details["overview"] = en_details.get("overview") or details.get("overview", "")
            except TMDbError:
                pass
        return details

    # --- Movies ---
    def get_trending(self, media_type: str = "movie", time_window: str = "week") -> list[dict[str, Any]]:
        return self._get(f"/trending/{media_type}/{time_window}").get("results", [])

    def get_top_rated(self) -> list[dict[str, Any]]:
        return self._get("/movie/top_rated").get("results", [])

    def get_now_playing(self) -> list[dict[str, Any]]:
        return self._get("/movie/now_playing").get("results", [])

    def get_upcoming(self) -> list[dict[str, Any]]:
        return self._get("/movie/upcoming").get("results", [])

    def get_popular(self, page: int = 1) -> list[dict[str, Any]]:
        return self._get("/movie/popular", params={"page": page}).get("results", [])

    def get_random_movie(self, family_mode: bool = False) -> Optional[dict[str, Any]]:
        if family_mode:
            return self._discover_random(**{
                "certification_country": "DE", "certification.lte": "6",
                "include_adult": "false", "vote_count.gte": "20",
            })
        page = random.randint(1, 20)
        results = self._get("/movie/popular", params={"page": page}).get("results", [])
        return random.choice(results) if results else None

    def get_random_by_mood(
        self, genre_ids: str, min_rating: float = 6.5, family_mode: bool = False
    ) -> Optional[dict[str, Any]]:
        """Pick a well-rated movie matching a curated mood/genre combination."""
        params = {
            "with_genres": genre_ids, "vote_average.gte": min_rating,
            "vote_count.gte": 150, "sort_by": "popularity.desc",
            "page": random.randint(1, 5),
        }
        if family_mode:
            params.update({"certification_country": "DE", "certification.lte": "6", "include_adult": "false"})
        results = self._get("/discover/movie", params=params).get("results", [])
        return random.choice(results) if results else None

    def get_hidden_gem(self, family_mode: bool = False) -> Optional[dict[str, Any]]:
        """Find a strong-rated, less-mainstream title using TMDb vote statistics."""
        params = {
            "vote_average.gte": 7.0, "vote_count.gte": 80,
            "vote_count.lte": 1500, "sort_by": "vote_average.desc",
            "page": random.randint(1, 5),
        }
        if family_mode:
            params.update({"certification_country": "DE", "certification.lte": "6", "include_adult": "false"})
        results = self._get("/discover/movie", params=params).get("results", [])
        return random.choice(results) if results else None

    def search_movies(self, query: str, page: int = 1, include_adult: bool = False) -> dict[str, Any]:
        return self._get(
            "/search/movie",
            params={"query": query, "page": page, "include_adult": str(include_adult).lower()},
        )

    def filter_family_movies(self, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep only titles with an explicit G/PG (US), FSK 0/6 (DE), or U/PG (GB) rating."""
        safe: list[dict[str, Any]] = []
        for item in results[:30]:
            movie_id = item.get("id")
            if not movie_id:
                continue
            try:
                details = self._get(
                    f"/movie/{movie_id}", params={"append_to_response": "release_dates"}
                )
            except TMDbError:
                continue
            if _has_family_movie_rating(details.get("release_dates", {}).get("results", [])):
                safe.append(item)
        return safe

    def filter_family_tv(self, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep TV titles with an explicit child/family rating; unknown ratings are excluded."""
        safe: list[dict[str, Any]] = []
        for item in results[:30]:
            tv_id = item.get("id")
            if not tv_id:
                continue
            try:
                details = self._get(
                    f"/tv/{tv_id}", params={"append_to_response": "content_ratings"}
                )
            except TMDbError:
                continue
            if _has_family_tv_rating(details.get("content_ratings", {}).get("results", [])):
                safe.append(item)
        return safe

    def get_movie_details(self, movie_id: int) -> dict[str, Any]:
        details = self._get(f"/movie/{movie_id}", params={"append_to_response": "videos,credits,keywords,release_dates,external_ids"})
        return self._with_overview_fallback(f"/movie/{movie_id}", details)

    def get_movie_providers(self, movie_id: int) -> dict[str, Any]:
        return self._get(f"/movie/{movie_id}/watch/providers").get("results", {})

    def get_similar_movies(self, movie_id: int) -> list[dict[str, Any]]:
        return self._get(f"/movie/{movie_id}/similar", params={"language": "en-US"}).get("results", [])

    def get_movie_recommendations(self, movie_id: int) -> list[dict[str, Any]]:
        return self._get(f"/movie/{movie_id}/recommendations", params={"language": "en-US"}).get("results", [])

    def get_movie_reviews(self, movie_id: int) -> list[dict[str, Any]]:
        """Try English, unfiltered, and Persian; TMDb reviews are often not fa-IR."""
        path = f"/movie/{movie_id}/reviews"
        for language in ("en-US", None, "fa-IR"):
            payload = self._get(
                path,
                params={"page": 1, "language": language},
                use_cache=True,
            )
            reviews = payload.get("results") or []
            if reviews:
                return reviews
        return []

    # --- TV ---
    def get_tv_trending(self, time_window: str = "week") -> list[dict[str, Any]]:
        return self._get(f"/trending/tv/{time_window}").get("results", [])

    def get_tv_airing_today(self) -> list[dict[str, Any]]:
        return self._get("/tv/airing_today").get("results", [])

    def get_tv_on_the_air(self) -> list[dict[str, Any]]:
        return self._get("/tv/on_the_air").get("results", [])

    def get_random_tv(self, family_mode: bool = False) -> Optional[dict[str, Any]]:
        page = random.randint(1, 20)
        results = self._get("/tv/popular", params={"page": page}).get("results", [])
        if family_mode:
            results = self.filter_family_tv(results)
        return random.choice(results) if results else None

    def get_random_tv_by_genre(
        self, genre_id: str, family_mode: bool = False
    ) -> Optional[dict[str, Any]]:
        results = self._get(
            "/discover/tv",
            params={
                "with_genres": genre_id,
                "sort_by": "popularity.desc",
                "vote_count.gte": 20,
                "page": random.randint(1, 10),
            },
        ).get("results", [])
        if family_mode:
            results = self.filter_family_tv(results)
        return random.choice(results) if results else None

    def get_tv_details(self, tv_id: int) -> dict[str, Any]:
        details = self._get(
            f"/tv/{tv_id}",
            params={"append_to_response": "videos,credits,external_ids,content_ratings"},
        )
        return self._with_overview_fallback(f"/tv/{tv_id}", details)

    def get_tv_season(self, tv_id: int, season_num: int) -> dict[str, Any]:
        return self._get(f"/tv/{tv_id}/season/{season_num}")

    def search_tv(self, query: str, page: int = 1) -> dict[str, Any]:
        return self._get("/search/tv", params={"query": query, "page": page})

    # --- People ---
    def search_person(self, query: str, page: int = 1) -> dict[str, Any]:
        return self._get("/search/person", params={"query": query, "page": page})

    def get_person_details(self, person_id: int) -> dict[str, Any]:
        return self._get(f"/person/{person_id}", params={"append_to_response": "movie_credits,tv_credits,external_ids"})

    def get_popular_people(self, page: int = 1) -> list[dict[str, Any]]:
        return self._get("/person/popular", params={"page": page}).get("results", [])

    # --- Discover ---
    def get_random_anime(
        self, genre_ids: str = "16", family_mode: bool = False
    ) -> Optional[dict[str, Any]]:
        """Discover Japanese animated TV series, not just anime feature films."""
        params = {
            "with_genres": genre_ids, "with_original_language": "ja",
            "sort_by": "popularity.desc", "vote_count.gte": 10,
            "page": random.randint(1, 10),
        }
        results = self._get("/discover/tv", params=params).get("results", [])
        if family_mode:
            results = self.filter_family_tv(results)
        return random.choice(results) if results else None

    def discover_movies(self, **params: Any) -> dict[str, Any]:
        return self._get("/discover/movie", params=params)

    def _discover_random(self, **extra_params: str) -> Optional[dict[str, Any]]:
        page = random.randint(1, 5)
        params = dict(extra_params)
        params["page"] = str(page)
        params.setdefault("sort_by", "popularity.desc")
        results = self._get("/discover/movie", params=params).get("results", [])
        return random.choice(results) if results else None

    def get_random_by_genre(self, genre_id: str, family_mode: bool = False) -> Optional[dict[str, Any]]:
        params: dict[str, Any] = {"with_genres": genre_id}
        if family_mode:
            params.update({"certification_country": "DE", "certification.lte": "6", "include_adult": "false"})
        return self._discover_random(**params)

    def get_random_by_company(self, company_id: str, family_mode: bool = False) -> Optional[dict[str, Any]]:
        params: dict[str, Any] = {"with_companies": company_id}
        if family_mode:
            params.update({"certification_country": "DE", "certification.lte": "6", "include_adult": "false"})
        return self._discover_random(**params)

    def get_random_by_crew(self, person_id: str, family_mode: bool = False) -> Optional[dict[str, Any]]:
        params: dict[str, Any] = {"with_crew": person_id}
        if family_mode:
            params.update({"certification_country": "DE", "certification.lte": "6", "include_adult": "false"})
        return self._discover_random(**params)

    def get_random_by_year(self, year: str) -> Optional[dict[str, Any]]:
        return self._discover_random(primary_release_year=year)

    def get_random_by_rating(self, min_rating: str) -> Optional[dict[str, Any]]:
        return self._discover_random(**{
            "vote_average.gte": min_rating,
            "sort_by": "vote_average.desc",
        })


# =========================================================================
# 6. FORMATTING HELPERS
# =========================================================================

def _e(text: Any) -> str:
    """Escapes a value for safe interpolation into an HTML-parsed Telegram
    message. Movie titles/overviews routinely contain '&', '<', '>' (e.g.
    "Tom & Jerry", "Star Wars: Episode I <1999>" style text) — without this,
    Telegram rejects the whole message with a parse error and the user gets
    silence instead of a movie card."""
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


def _extract_director(crew: list[dict]) -> Optional[str]:
    for person in crew:
        if person.get("job") == "Director":
            return person.get("name")
    return None


def _extract_top_cast(cast: list[dict], limit: int = 3) -> Optional[str]:
    names = [p.get("name", "") for p in cast[:limit] if p.get("name")]
    return ", ".join(names) if names else None


def _format_providers(providers: dict[str, Any], region: str = "US") -> str:
    """Format watch providers for a given region."""
    if not providers:
        return ""
    region_data = providers.get(region) or providers.get("US") or next(iter(providers.values()), {})
    if not region_data:
        return ""
    lines = []
    for provider_type in ("flatrate", "rent", "buy"):
        items = region_data.get(provider_type, [])
        if items:
            names = ", ".join(_e(p.get("provider_name", "")) for p in items[:5])
            emoji = {"flatrate": "📺", "rent": "🎫", "buy": "💳"}.get(provider_type, "▶️")
            label = {"flatrate": "Stream", "rent": "Rent", "buy": "Buy"}.get(provider_type, provider_type)
            lines.append(f"{emoji} <b>{label}:</b> {names}")
    return "\n".join(lines) + "\n" if lines else ""


def _family_certification(release_dates: list[dict]) -> Optional[str]:
    """Return a known safe movie classification; unknown ratings are not family-safe."""
    by_region = {item.get("iso_3166_1"): item.get("release_dates", []) for item in release_dates}
    for region in ("US", "DE", "GB"):
        for release in by_region.get(region, []):
            value = (release.get("certification") or "").strip().upper()
            if region == "US" and value in {"G", "PG"}:
                return value
            if region == "DE" and value in {"0", "6"}:
                return f"FSK {value}"
            if region == "GB" and value in {"U", "PG"}:
                return value
    return None


def _has_family_movie_rating(release_dates: list[dict]) -> bool:
    return _family_certification(release_dates) is not None


def _has_family_tv_rating(results: list[dict]) -> bool:
    by_region = {item.get("iso_3166_1"): item.get("rating", "") for item in results}
    for region in ("US", "DE", "GB"):
        value = str(by_region.get(region, "")).strip().upper()
        if region == "US" and value in {"TV-Y", "TV-Y7", "TV-G", "TV-PG"}:
            return True
        if region == "DE" and value in {"0", "6"}:
            return True
        if region == "GB" and value in {"U", "PG"}:
            return True
    return False


def _format_tv_certification(results: list[dict]) -> str:
    ratings = {item.get("iso_3166_1"): item.get("rating", "") for item in results}
    for region in ("DE", "US", "GB"):
        value = str(ratings.get(region, "")).strip().upper()
        if not value:
            continue
        if region == "DE":
            label = {"0": "همه سنین (FSK 0)", "6": "۶+ (FSK 6)", "12": "۱۲+ (FSK 12)",
                     "16": "۱۶+ (FSK 16)", "18": "۱۸+ (FSK 18)"}.get(value, f"رده‌بندی {value}")
        else:
            label = {"TV-Y": "مناسب خردسالان", "TV-Y7": "۷+",
                     "TV-G": "همه سنین", "TV-PG": "با راهنمایی والدین",
                     "TV-14": "۱۴+", "TV-MA": "۱۸+"}.get(value, f"رده‌بندی {value}")
        return f"👨‍👩‍👧‍👦 <b>رده سنی سریال:</b> {_e(label)}\n"
    return "ℹ️ <b>رده سنی سریال:</b> نامشخص\n"


def _format_certification(release_dates: list[dict], region: str = "DE") -> str:
    regions = [region] + [r for r in ("DE", "US", "GB") if r != region]
    ratings = {rd.get("iso_3166_1"): rd.get("release_dates", []) for rd in release_dates}
    for code in regions:
        for entry in ratings.get(code, []):
            cert = (entry.get("certification") or "").strip().upper()
            if not cert:
                continue
            if code == "DE":
                label = {"0": "همه سنین (FSK 0)", "6": "۶+ (FSK 6)",
                         "12": "۱۲+ (FSK 12)", "16": "۱۶+ (FSK 16)",
                         "18": "۱۸+ (FSK 18)"}.get(cert, f"رده‌بندی {cert}")
            else:
                label = {"G": "همه سنین", "PG": "با راهنمایی والدین",
                         "PG-13": "۱۳+", "R": "۱۷+", "NC-17": "۱۸+",
                         "U": "همه سنین", "12": "۱۲+", "15": "۱۵+", "18": "۱۸+"}.get(
                             cert, f"رده‌بندی {cert}"
                         )
            return f"🔞 <b>رده سنی پیشنهادی:</b> {_e(label)}\n"
    return "ℹ️ <b>رده سنی:</b> نامشخص\n"


def _format_keywords(keywords: list[dict]) -> str:
    if not keywords:
        return ""
    names = ", ".join(_e(k.get("name", "")) for k in keywords[:8])
    return f"🏷 <b>Keywords:</b> {names}\n"


def _format_external_ids(
    external_ids: dict[str, Any], media_type: str = "movie"
) -> str:
    links = []
    imdb = external_ids.get("imdb_id")
    if imdb:
        links.append(f'<a href="https://www.imdb.com/title/{imdb}">🎬 IMDb</a>')
    tmdb = external_ids.get("id")
    if tmdb:
        tmdb_kind = "tv" if media_type in ("tv", "anime_tv") else "movie"
        links.append(f'<a href="https://www.themoviedb.org/{tmdb_kind}/{tmdb}">📊 TMDb</a>')
    return " | ".join(links) + "\n" if links else ""


def format_movie_caption(
    item: dict[str, Any],
    media_type: str = "movie",
    user_rating: Optional[int] = None,
    providers: Optional[dict[str, Any]] = None,
) -> str:
    if media_type in ("tv", "anime_tv"):
        title = _e(item.get("name") or item.get("original_name") or "بدون عنوان")
        date_value = item.get("first_air_date") or "----"
        icon = "🎌" if media_type == "anime_tv" else "📺"
    elif media_type == "anime":
        title = _e(item.get("title") or item.get("original_title") or "بدون عنوان")
        date_value = item.get("release_date") or "----"
        icon = "🎌"
    else:
        title = _e(item.get("title") or item.get("original_title") or "بدون عنوان")
        date_value = item.get("release_date") or "----"
        icon = "🎬"

    year = date_value[:4]
    rating = item.get("vote_average", 0)
    vote_count = item.get("vote_count", 0)
    overview = _e(item.get("overview") or "توضیحاتی برای این عنوان موجود نیست.")
    if len(overview) > 500:
        overview = overview[:497] + "..."

    tagline = _e(item.get("tagline", ""))
    tagline_line = f"<i>{tagline}</i>\n\n" if tagline else ""

    genres = item.get("genres")
    genre_line = ""
    if genres:
        names = ", ".join(_e(g["name"]) for g in genres)
        genre_line = f"🎭 <b>ژانر:</b> {names}\n"

    runtime_line = ""
    if media_type in ("tv", "anime_tv"):
        episode_runtimes = item.get("episode_run_time") or []
        if episode_runtimes:
            runtime_line = f"⏱ <b>مدت هر قسمت:</b> {episode_runtimes[0]} دقیقه\n"
        seasons = item.get("number_of_seasons")
        episodes = item.get("number_of_episodes")
        if seasons:
            runtime_line += f"📊 <b>فصل:</b> {seasons} | <b>قسمت:</b> {episodes or 'N/A'}\n"
        status = _e(item.get("status", ""))
        if status:
            runtime_line += f"📡 <b>وضعیت:</b> {status}\n"
    else:
        runtime = item.get("runtime")
        if runtime:
            hours = runtime // 60
            mins = runtime % 60
            runtime_str = f"{hours}h {mins}m" if hours else f"{mins}m"
            runtime_line = f"⏱ <b>مدت زمان:</b> {runtime_str}\n"

    # Only show director/cast if we actually fetched credits for this item —
    # otherwise this silently prints "Unknown"/"N/A" on every TV/anime card.
    credits = item.get("credits") or {}
    director = _extract_director(credits.get("crew", []))
    top_cast = _extract_top_cast(credits.get("cast", []))
    crew_line = ""
    if director:
        crew_line += f"🎬 <b>کارگردان:</b> {_e(director)}\n"
    if top_cast:
        crew_line += f"🎭 <b>بازیگران:</b> {_e(top_cast)}\n"

    budget = item.get("budget")
    revenue = item.get("revenue")
    money_line = ""
    if budget and budget > 0:
        money_line += f"💰 <b>بودجه:</b> ${budget:,.0f}\n"
    if revenue and revenue > 0:
        money_line += f"💵 <b>فروش:</b> ${revenue:,.0f}\n"

    companies = item.get("production_companies", [])
    company_line = ""
    if companies:
        company_names = ", ".join(_e(c["name"]) for c in companies[:3])
        company_line = f"🏢 <b>استودیو:</b> {company_names}\n"

    # Keywords & Certification
    keywords = item.get("keywords", {}).get("keywords", [])
    keywords_line = _format_keywords(keywords)

    if media_type in ("tv", "anime_tv"):
        cert_line = _format_tv_certification(item.get("content_ratings", {}).get("results", []))
    else:
        release_dates = item.get("release_dates", {}).get("results", [])
        cert_line = _format_certification(release_dates)

    # External links
    external_ids = item.get("external_ids", {})
    if not external_ids and "id" in item:
        external_ids = {"id": item["id"]}
    links_line = _format_external_ids(external_ids, media_type)

    # Providers
    providers_line = ""
    if providers:
        providers_line = _format_providers(providers)

    user_rating_line = ""
    if user_rating:
        stars = "⭐" * (user_rating // 2) + ("½" if user_rating % 2 else "")
        user_rating_line = f"\n🎯 <b>امتیاز شما:</b> {stars} ({user_rating}/10)"

    return add_bot_footer(
        f"{icon} <b>{title}</b> ({year})\n"
        f"⭐ <b>امتیاز:</b> {rating:.1f}/10 <i>({vote_count:,} رأی)</i>\n"
        f"{genre_line}"
        f"{runtime_line}"
        f"{crew_line}"
        f"{company_line}"
        f"{cert_line}"
        f"{keywords_line}"
        f"{money_line}"
        f"{providers_line}"
        f"{links_line}"
        f"\n{tagline_line}"
        f"{overview}"
        f"{user_rating_line}"
    )


def format_person_caption(person: dict[str, Any]) -> str:
    name = _e(person.get("name", "Unknown"))
    known_for = _e(person.get("known_for_department", ""))
    birthday = _e(person.get("birthday") or "N/A")
    place = _e(person.get("place_of_birth") or "N/A")
    bio = _e(person.get("biography") or "Biography not available.")
    if len(bio) > 600:
        bio = bio[:597] + "..."

    movie_credits = person.get("movie_credits", {})
    cast = movie_credits.get("cast", [])
    known_titles = ", ".join(_e(m.get("title", "")) for m in cast[:5] if m.get("title"))

    # External links
    ext = person.get("external_ids", {})
    links = []
    imdb = ext.get("imdb_id")
    if imdb:
        links.append(f'<a href="https://www.imdb.com/name/{imdb}">🎬 IMDb</a>')
    tmdb_id = person.get("id")
    if tmdb_id:
        links.append(f'<a href="https://www.themoviedb.org/person/{tmdb_id}">📊 TMDb</a>')
    links_line = " | ".join(links) + "\n" if links else ""

    return add_bot_footer(
        f"🎭 <b>{name}</b>\n"
        f"🎬 <b>حرفه:</b> {known_for}\n"
        f"🎂 <b>تولد:</b> {birthday}\n"
        f"📍 <b>محل تولد:</b> {place}\n"
        f"{links_line}\n"
        f"📝 <b>بیوگرافی:</b>\n{bio}\n"
        f"\n🎞 <b>آثار شناخته‌شده:</b> {known_titles or 'N/A'}"
    )


def translate_review_to_persian(text: str) -> Optional[str]:
    """Translate a TMDb review to Persian; fall back cleanly if translation is unavailable."""
    if not text or not text.strip():
        return None
    if any("\u0600" <= char <= "\u06FF" for char in text):
        return text
    try:
        response = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "fa", "dt": "t", "q": text[:4500]},
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        translated = "".join(
            part[0] for part in (payload[0] or []) if isinstance(part, list) and part and part[0]
        )
        return translated.strip() or None
    except (requests.RequestException, ValueError, TypeError, IndexError) as exc:
        log.warning("Review translation unavailable: %s", exc)
        return None


def format_review(review: dict[str, Any]) -> str:
    author = _e(review.get("author", "کاربر ناشناس"))
    rating = review.get("author_details", {}).get("rating")
    translated = review.get("translated_content") or ""
    raw = translated or review.get("content", "")
    content = _e(raw)
    if len(content) > 800:
        content = content[:797] + "..."
    rating_str = f"⭐ {rating}/10" if rating else ""
    note = "🇮🇷 ترجمه فارسی" if translated else "🌐 متن اصلی (ترجمه خودکار در دسترس نبود یا متن فارسی بود)"
    return f"📝 <b>نقد {author}</b> {rating_str}\n<i>{note}</i>\n\n{content}"


def format_season_caption(season: dict[str, Any], tv_title: str) -> str:
    name = _e(season.get("name", "Season"))
    overview = _e(season.get("overview") or "No overview available.")
    if len(overview) > 400:
        overview = overview[:397] + "..."
    episodes = season.get("episodes", [])
    episode_count = len(episodes)
    air_date = season.get("air_date") or "----"
    return add_bot_footer(
        f"📺 <b>{_e(tv_title)}</b> — {name}\n"
        f"📅 <b>تاریخ پخش:</b> {air_date}\n"
        f"📊 <b>تعداد قسمت:</b> {episode_count}\n\n"
        f"{overview}"
    )


def poster_url(item: dict[str, Any]) -> Optional[str]:
    path = item.get("poster_path") or item.get("profile_path")
    return f"{TMDB_IMAGE_BASE}{path}" if path else None


def backdrop_url(item: dict[str, Any]) -> Optional[str]:
    path = item.get("backdrop_path")
    return f"{TMDB_BACKDROP_BASE}{path}" if path else None


def get_youtube_trailer(item: dict[str, Any]) -> Optional[str]:
    videos = (item.get("videos") or {}).get("results", [])
    for video in videos:
        if video.get("site") == "YouTube" and video.get("type") in ("Trailer", "Teaser"):
            return f"https://www.youtube.com/watch?v={video.get('key')}"
    return None


# =========================================================================
# 8. KEYBOARDS
# =========================================================================

GENRES: list[tuple[str, str]] = [
    ("28", "⚔️ اکشن"), ("12", "🧭 ماجراجویی"),
    ("16", "🎨 انیمیشن"), ("35", "😂 کمدی"),
    ("80", "🕵️ جنایی"), ("99", "🎞 مستند"),
    ("18", "🎭 درام"), ("10751", "👨‍👩‍👧‍👦 خانوادگی"),
    ("14", "🐉 فانتزی"), ("36", "🏛 تاریخی"),
    ("27", "👻 ترسناک"), ("10402", "🎵 موسیقی"),
    ("9648", "🧩 معمایی"), ("10749", "❤️ عاشقانه"),
    ("878", "🚀 علمی‌تخیلی"), ("53", "🔪 دلهره‌آور"),
    ("10752", "🪖 جنگی"), ("37", "🤠 وسترن"),
]

ANIME_GENRES: list[tuple[str, str]] = [
    ("16", "🌸 همه انیمه‌ها"),
    ("16,10759", "⚔️ اکشن و ماجراجویی"),
    ("16,35", "😂 کمدی"),
    ("16,18", "🎭 درام و احساسی"),
    ("16,10765", "🐉 فانتزی و علمی‌تخیلی"),
    ("16,9648", "🧩 معمایی"),
    ("16,10751", "👨‍👩‍👧‍👦 خانوادگی"),
    ("16,80", "🕵️ جنایی"),
    ("16,10762", "🧒 کودک"),
    ("16,99", "📚 مستند"),
    ("16,10768", "⚔️ سیاسی و جنگی"),
    ("16,10766", "💞 ملودرام"),
]

TV_GENRES: list[tuple[str, str]] = [
    ("10759", "⚔️ اکشن و ماجراجویی"),
    ("16", "🎨 انیمیشن"),
    ("35", "😂 کمدی"),
    ("80", "🕵️ جنایی"),
    ("99", "🎞 مستند"),
    ("18", "🎭 درام"),
    ("10751", "👨‍👩‍👧‍👦 خانوادگی"),
    ("10762", "🧒 کودک"),
    ("9648", "🧩 معمایی"),
    ("10763", "📰 اخبار"),
    ("10764", "🎥 واقع‌نما"),
    ("10765", "🚀 علمی‌تخیلی و فانتزی"),
    ("10766", "💞 ملودرام"),
    ("10767", "🎤 گفتگو"),
    ("10768", "🏛 سیاسی و جنگی"),
    ("37", "🤠 وسترن"),
]

COLLECTIONS: list[tuple[str, str, str]] = [
    ("company", "420", "🦸 مارول"),
    ("company", "3", "🧸 پیکسار"),
    ("company", "10342", "🎨 استودیو جیبلی"),
    ("crew", "525", "🎬 کریستوفر نولان"),
]

PAGE_SIZE = 5


MOODS: dict[str, dict[str, Any]] = {
    "chill": {"title": "ریلکس و حال‌خوب", "emoji": "🌿", "genres": "35|16|10751", "rating": 6.4},
    "mind": {"title": "ذهن‌درگیرکن و خفن", "emoji": "🧠", "genres": "878|9648|53", "rating": 6.8},
    "adrenaline": {"title": "آدرنالین خالص", "emoji": "⚡", "genres": "28|12|53", "rating": 6.5},
    "date": {"title": "قرار دونفره", "emoji": "💘", "genres": "10749|35", "rating": 6.3},
    "dark": {"title": "دارک و مرموز", "emoji": "🌙", "genres": "27|53|9648", "rating": 6.4},
    "emotional": {"title": "احساسی و عمیق", "emoji": "🥹", "genres": "18|10749", "rating": 6.8},
}


def main_menu_keyboard() -> InlineKeyboardMarkup:
    """Trend-forward menu: trending and mood discovery are the first actions."""
    buttons = [
        [
            InlineKeyboardButton("🔥 ترندهای داغ", callback_data="menu:trending"),
            InlineKeyboardButton("✨ انتخاب با وایب", callback_data="menu:mood"),
        ],
        [InlineKeyboardButton("💘 سوایپ فیلم (جدید)", callback_data="sw:start")],
        [
            InlineKeyboardButton("🎲 سورپرایزم کن", callback_data="menu:random"),
            InlineKeyboardButton("💎 جواهر پنهان", callback_data="menu:hidden_gem"),
        ],
        [
            InlineKeyboardButton("🔎 جست‌وجوی فیلم", callback_data="menu:search"),
            InlineKeyboardButton("🎭 ژانرها", callback_data="menu:genres"),
        ],
        [
            InlineKeyboardButton("📺 سریال و ژانرها", callback_data="menu:tv"),
            InlineKeyboardButton("🎌 انیمه", callback_data="menu:anime"),
        ],
        [
            InlineKeyboardButton("🎯 چالش سینمایی", callback_data="menu:quiz"),
            InlineKeyboardButton("💎 سرگرمی و کشف", callback_data="menu:hidden_gem"),
        ],
        [
            InlineKeyboardButton("❤️ علاقه‌مندی‌ها", callback_data="menu:favorites"),
            InlineKeyboardButton("📌 واچ‌لیست", callback_data="menu:watchlist"),
        ],
        [
            InlineKeyboardButton("🏆 برترین‌ها", callback_data="menu:top_rated"),
            InlineKeyboardButton("🗓 تازه‌ها", callback_data="menu:now_playing"),
        ],
        [
            InlineKeyboardButton("🎬 مجموعه‌ها", callback_data="menu:collections"),
            InlineKeyboardButton("🔍 جست‌وجوی بازیگر", callback_data="menu:person"),
        ],
        [
            InlineKeyboardButton("📊 پروفایل", callback_data="menu:stats"),
            InlineKeyboardButton("⚙️ تنظیمات", callback_data="menu:settings"),
        ],
        [
            InlineKeyboardButton("📜 تاریخچه", callback_data="menu:history"),
            InlineKeyboardButton("❔ راهنما", callback_data="menu:help"),
        ],
    ]
    webapp_url = os.getenv("WEBAPP_URL", "").strip()
    if webapp_url:
        if webapp_url.startswith("https://"):
            buttons.insert(0, [InlineKeyboardButton("🌐 باز کردن اپ سینما", web_app=WebAppInfo(url=webapp_url))])
        else:
            log.warning("WEBAPP_URL must use HTTPS; Mini App button was not added.")
    return InlineKeyboardMarkup(buttons)

def navigation_keyboard() -> ReplyKeyboardMarkup:
    """Persistent bottom navigation for the most common actions."""
    return ReplyKeyboardMarkup(
        [
            ["🏠 خانه", "✨ وایب", "🔥 ترندها"],
            ["🔎 جست‌وجو", "❤️ علاقه‌مندی", "📌 واچ‌لیست"],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="اسم فیلم را بنویس یا از منوی پایین انتخاب کن…",
    )


NAVIGATION_ACTIONS = {
    "🏠 خانه": "home",
    "✨ وایب": "mood",
    "🔥 ترندها": "trending",
    "🔎 جست‌وجو": "search",
    "❤️ علاقه‌مندی": "favorites",
    "📌 واچ‌لیست": "watchlist",
}

def mood_keyboard() -> InlineKeyboardMarkup:
    rows = []
    mood_items = list(MOODS.items())
    for i in range(0, len(mood_items), 2):
        row = []
        for key, mood in mood_items[i:i + 2]:
            row.append(InlineKeyboardButton(
                f"{mood['emoji']} {mood['title']}", callback_data=f"mood:{key}"
            ))
        rows.append(row)
    rows.append([InlineKeyboardButton("🎲 خودت انتخاب کن", callback_data="menu:random")])
    rows.append([InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def genres_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(GENRES), 2):
        pair = GENRES[i : i + 2]
        rows.append(
            [InlineKeyboardButton(label, callback_data=f"genre:{gid}") for gid, label in pair]
        )
    rows.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def anime_genres_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(ANIME_GENRES), 2):
        rows.append([
            InlineKeyboardButton(label, callback_data=f"animegenre:{genre_id}")
            for genre_id, label in ANIME_GENRES[i:i + 2]
        ])
    rows.append([InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def series_genres_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(TV_GENRES), 2):
        rows.append([
            InlineKeyboardButton(label, callback_data=f"tvgenre:{genre_id}")
            for genre_id, label in TV_GENRES[i:i + 2]
        ])
    rows.append([
        InlineKeyboardButton("🎲 سریال تصادفی", callback_data="menu:tv_random"),
        InlineKeyboardButton("🏠 خانه", callback_data="menu:home"),
    ])
    return InlineKeyboardMarkup(rows)


def quiz_keyboard(correct_id: int, options: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            f"{index}. {item.get('title') or item.get('original_title') or 'بدون عنوان'}",
            callback_data=f"quiz:{correct_id}:{item['id']}",
        )]
        for index, item in enumerate(options, 1)
    ]
    rows.append([InlineKeyboardButton("🔄 سؤال تازه", callback_data="menu:quiz")])
    rows.append([InlineKeyboardButton("🏠 خانه", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def collections_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(COLLECTIONS), 2):
        pair = COLLECTIONS[i : i + 2]
        rows.append(
            [
                InlineKeyboardButton(label, callback_data=f"collection:{kind}:{cid}")
                for kind, cid, label in pair
            ]
        )
    rows.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def simple_actions_keyboard(refresh_action: str, refresh_label: str) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(refresh_label, callback_data=f"menu:{refresh_action}")],
        [InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(buttons)


def movie_actions_keyboard(
    movie_id: int,
    is_favorite: bool,
    is_watchlist: bool,
    user_rating: Optional[int],
    refresh_callback: str = "menu:random",
    refresh_label: str = "🎲 یکی دیگه نشون بده",
    trailer_url: Optional[str] = None,
) -> InlineKeyboardMarkup:
    fav_label = "💔 حذف از علاقه‌مندی" if is_favorite else "❤️ ذخیره"
    wl_label = "➖ حذف از واچ‌لیست" if is_watchlist else "📌 بعداً می‌بینم"
    wl_data = f"unwl:{movie_id}" if is_watchlist else f"wl:{movie_id}"
    rate_label = f"⭐ امتیاز {user_rating}/10" if user_rating else "⭐ امتیاز بده"

    first_row = [
        InlineKeyboardButton("📝 نقدها", callback_data=f"reviews:{movie_id}"),
        InlineKeyboardButton("🧩 مشابه‌ها", callback_data=f"similar:{movie_id}"),
    ]
    rows = [first_row]
    if trailer_url:
        rows.append([InlineKeyboardButton("🎬 تماشای تریلر", url=trailer_url)])

    rows.extend([
        [
            InlineKeyboardButton(fav_label, callback_data=f"fav:{movie_id}"),
            InlineKeyboardButton(wl_label, callback_data=wl_data),
        ],
        [
            InlineKeyboardButton(rate_label, callback_data=f"ratemenu:{movie_id}"),
            InlineKeyboardButton("🎯 مرتبط", callback_data=f"rec:{movie_id}"),
        ],
        [
            InlineKeyboardButton("📤 اشتراک‌گذاری", switch_inline_query=f"id{movie_id}"),
            InlineKeyboardButton("🏠 خانه", callback_data="menu:home"),
        ],
        [InlineKeyboardButton(refresh_label, callback_data=refresh_callback)],
    ])
    return InlineKeyboardMarkup(rows)

def tv_actions_keyboard(
    tv_id: int,
    refresh_callback: str = "menu:tv",
    refresh_label: str = "🔄 سریال دیگر",
) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton("📂 فصل‌ها", callback_data=f"seasons:{tv_id}")],
        [InlineKeyboardButton(refresh_label, callback_data=refresh_callback)],
        [InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(buttons)


def rating_keyboard(movie_id: int) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton("⭐", callback_data=f"rate:{movie_id}:2"),
            InlineKeyboardButton("⭐⭐", callback_data=f"rate:{movie_id}:4"),
            InlineKeyboardButton("⭐⭐⭐", callback_data=f"rate:{movie_id}:6"),
            InlineKeyboardButton("⭐⭐⭐⭐", callback_data=f"rate:{movie_id}:8"),
            InlineKeyboardButton("⭐⭐⭐⭐⭐", callback_data=f"rate:{movie_id}:10"),
        ],
        [InlineKeyboardButton("⬅ Back", callback_data=f"view:{movie_id}")],
    ]
    return InlineKeyboardMarkup(buttons)


def list_pagination_keyboard(
    current_page: int,
    total_pages: int,
    list_type: str,
) -> InlineKeyboardMarkup:
    buttons = []
    nav = []
    if current_page > 0:
        nav.append(InlineKeyboardButton("⬅ Prev", callback_data=f"page:{list_type}:{current_page - 1}"))
    nav.append(InlineKeyboardButton(f"📄 {current_page + 1}/{total_pages}", callback_data="noop"))
    if current_page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next ➡", callback_data=f"page:{list_type}:{current_page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(buttons)


def search_results_keyboard(
    results: list[dict[str, Any]],
    prefix: str = "view",
    page: int = 1,
    total_pages: int = 1,
) -> InlineKeyboardMarkup:
    # NOTE: the search query itself is deliberately NOT embedded in
    # callback_data — Telegram caps callback_data at 64 bytes, and a
    # longer (especially Persian/UTF-8) query would silently break every
    # multi-result search. The query is read back from user_data instead.
    buttons = []
    for i, item in enumerate(results[:6], 1):
        title = item.get("title") or item.get("name") or "Untitled"
        year = (item.get("release_date") or item.get("first_air_date") or "----")[:4]
        buttons.append([InlineKeyboardButton(f"{i}. {title} ({year})", callback_data=f"{prefix}:{item['id']}")])

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅ Prev", callback_data=f"searchpage:{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(f"📄 {page}/{total_pages}", callback_data="noop"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Next ➡", callback_data=f"searchpage:{page + 1}"))
    if nav:
        buttons.append(nav)

    buttons.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(buttons)


def person_results_keyboard(people: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    buttons = []
    for i, person in enumerate(people[:6], 1):
        name = person.get("name", "Unknown")
        dept = person.get("known_for_department", "")
        label = f"{i}. {name}" + (f" ({dept})" if dept else "")
        buttons.append([InlineKeyboardButton(label, callback_data=f"person:{person['id']}")])
    buttons.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(buttons)


def seasons_keyboard(tv_id: int, seasons: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    buttons = []
    for season in seasons:
        num = season.get("season_number")
        name = season.get("name", f"Season {num}")
        if num is not None:
            buttons.append([InlineKeyboardButton(name, callback_data=f"season:{tv_id}:{num}")])
    buttons.append([InlineKeyboardButton("⬅ Back", callback_data=f"viewtv:{tv_id}")])
    buttons.append([InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(buttons)


def settings_keyboard(
    lang: str, daily: int, adult_filter: int = 1, family_mode: int = 0
) -> InlineKeyboardMarkup:
    daily_label = "🔔 پیشنهاد روزانه: روشن" if daily else "🔕 پیشنهاد روزانه: خاموش"
    adult_label = "🔞 محتوای بزرگسال: مسدود" if adult_filter else "🔞 محتوای بزرگسال: آزاد"
    family_label = "👨‍👩‍👧‍👦 تماشای خانوادگی: روشن" if family_mode else "👨‍👩‍👧‍👦 تماشای خانوادگی: خاموش"
    buttons = [
        [InlineKeyboardButton(daily_label, callback_data="toggle:daily")],
        [InlineKeyboardButton(adult_label, callback_data="toggle:adult")],
        [InlineKeyboardButton(family_label, callback_data="toggle:family")],
        [InlineKeyboardButton("🗑 پاک کردن تاریخچه", callback_data="clear:history")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(buttons)


def back_to_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Main Menu", callback_data="menu:home")]]
    )


# =========================================================================
# 9. GLOBALS
# =========================================================================

WELCOME_TEXT = (
    "🎬 <b>به MovieBot خوش اومدی!</b>\n"
    "<i>فیلم بعدی‌ات فقط چند تا کلیک با تو فاصله داره.</i>\n\n"
    "✨ حال‌وهواتو انتخاب کن تا از بین فیلم‌های TMDb یه پیشنهاد متناسب پیدا کنیم.\n"
    "🔥 ترندها، 💎 فیلم‌های کمترشناخته‌شده، 🎌 انیمه و 📺 سریال رو کشف کن.\n\n"
    "<b>ترفند:</b> اسم فیلم یا سریال رو همین‌جا بفرست تا سریع پیداش کنیم.\n"
    "👇 از منو شروع کن؛ امشب چی می‌بینیم؟"
)

HELP_TEXT = (
    "❔ <b>راهنمای MovieBot</b>\n\n"
    "✨ <b>انتخاب با وایب:</b> پیشنهاد فیلم بر اساس حال‌وهوای امشبت و ترکیب ژانر، امتیاز و محبوبیت در TMDb.\n"
    "🔥 <b>ترندها:</b> فیلم‌ها و سریال‌های محبوب این روزها.\n"
    "💎 <b>جواهر پنهان:</b> فیلم‌های خوش‌امتیاز و کمترشناخته‌شده.\n"
    "🎲 <b>سورپرایزم کن:</b> یک انتخاب تصادفی.\n"
    "🎭 <b>ژانرها:</b> انتخاب مستقیم سبک موردعلاقه.\n"
    "❤️ <b>علاقه‌مندی‌ها و واچ‌لیست:</b> ذخیره فیلم‌ها برای بعداً.\n"
    "⭐ <b>امتیازدهی:</b> ثبت امتیاز شخصی برای هر فیلم.\n"
    "📊 <b>پروفایل سینمایی:</b> آمار فعالیت و سلیقه‌ات.\n\n"
    "برای جست‌وجو فقط اسم فیلم یا سریال رو ارسال کن. ❤️"
)


# =========================================================================
# 10. HANDLERS
# =========================================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    user = update.effective_user
    if user is not None:
        db.upsert_user(user.id, user.username)
        log.info("User started bot: id=%s username=%s", user.id, user.username)

    _reset_pending_interaction_state(context.user_data, "home")
    await _reply_replacing_screen(
        update.message, context, add_bot_footer(WELCOME_TEXT),
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_keyboard(),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply_replacing_screen(
        update.message, context, add_bot_footer(HELP_TEXT),
        parse_mode=ParseMode.HTML,
        reply_markup=back_to_menu_keyboard(),
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.bot_data["config"]
    user = update.effective_user
    if user is None or config.admin_id is None or user.id != config.admin_id:
        await _reply_replacing_screen(update.message, context, "⛔ This command is for admins only.")
        return

    db: Database = context.bot_data["db"]
    await _reply_replacing_screen(update.message, context, f"👥 Total users: {db.user_count()}")


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.bot_data["config"]
    user = update.effective_user
    if user is None or config.admin_id is None or user.id != config.admin_id:
        await _reply_replacing_screen(update.message, context, "⛔ Admin only.")
        return
    context.user_data["awaiting_broadcast"] = True
    await _reply_replacing_screen(
        update.message, context, "📢 Send the message you want to broadcast to all users.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel", callback_data="menu:home")]]),
    )


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    telegram_id = update.effective_user.id
    settings = db.get_user_settings(telegram_id)
    await _reply_replacing_screen(
        update.message, context, "⚙️ <b>Settings</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=settings_keyboard(settings["language"], settings["daily_recommendation"], settings["adult_filter"], settings["family_mode"]),
    )


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    telegram_id = update.effective_user.id
    history = db.get_search_history(telegram_id, limit=10)
    if not history:
        await _reply_replacing_screen(
            update.message, context, "📜 No search history yet.",
            reply_markup=back_to_menu_keyboard()
        )
        return
    lines = [f"• {_e(row['query'])} — <i>{row['searched_at']}</i>" for row in history]
    await _reply_replacing_screen(
        update.message, context, "📜 <b>Recent Searches:</b>\n\n" + "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=back_to_menu_keyboard(),
    )


async def cmd_mystats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    telegram_id = update.effective_user.id
    fav_count = db.count_favorites(telegram_id)
    wl_count = db.count_watchlist(telegram_id)
    rating_count = db.get_user_rating_count(telegram_id)
    avg_rating = db.get_user_avg_rating(telegram_id)
    history = db.get_search_history(telegram_id, limit=1)

    avg_str = f"{avg_rating:.1f}/10" if avg_rating else "N/A"
    last_search = history[0]["query"] if history else "N/A"

    text = (
        f"📊 <b>پروفایل سینمایی تو</b>\n\n"
        f"❤️ <b>علاقه‌مندی‌ها:</b> {fav_count}\n"
        f"📌 <b>واچ‌لیست:</b> {wl_count}\n"
        f"⭐ <b>تعداد امتیازها:</b> {rating_count}\n"
        f"📈 <b>میانگین امتیاز:</b> {avg_str}\n"
        f"🔎 <b>آخرین جست‌وجو:</b> {last_search}\n"
    )
    await _reply_replacing_screen(update.message, context, text, parse_mode=ParseMode.HTML, reply_markup=back_to_menu_keyboard())


async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    telegram_id = update.effective_user.id

    favorites = db.list_favorites(telegram_id, limit=1000)
    watchlist = db.list_watchlist(telegram_id, limit=1000)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Type", "Movie ID", "Title"])
    for row in favorites:
        writer.writerow(["favorite", row["movie_id"], row["title"]])
    for row in watchlist:
        writer.writerow(["watchlist", row["movie_id"], row["title"]])

    data = output.getvalue().encode("utf-8")
    await _document_replacing_screen(
        update.message, context, data,
        filename="moviebot_export.csv",
        caption="📤 <b>Your exported data</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=back_to_menu_keyboard(),
    )


# --- Shared send helpers ---

async def _delete_callback_source(update_or_query) -> None:
    """Remove an old inline screen when moving to a new result."""
    if not hasattr(update_or_query, "data"):
        return
    message = getattr(update_or_query, "message", None)
    if message is not None:
        try:
            await message.delete()
        except Exception as exc:
            log.debug("Could not delete previous callback screen: %s", exc)


async def _remember_screen(context: ContextTypes.DEFAULT_TYPE, message):
    message_id = getattr(message, "message_id", None)
    if message_id is not None:
        context.user_data["active_screen_message_id"] = message_id
    return message


async def _delete_previous_screen(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    message_id = context.user_data.pop("active_screen_message_id", None)
    if message_id is None:
        return
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception as exc:
        log.debug("Could not delete previous screen %s: %s", message_id, exc)


async def _reply_replacing_screen(message, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    """Send one new bot screen after removing the previous tracked screen."""
    await _delete_previous_screen(context, message.chat_id)
    sent = await message.reply_text(text, **kwargs)
    return await _remember_screen(context, sent)


async def _document_replacing_screen(message, context: ContextTypes.DEFAULT_TYPE, document, **kwargs):
    """Send a document after removing the previous tracked screen."""
    await _delete_previous_screen(context, message.chat_id)
    sent = await message.reply_document(document=document, **kwargs)
    return await _remember_screen(context, sent)


async def _replace_callback_text(query, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    """Edit a text screen in place; replace media cards with a single text screen."""
    try:
        edited = await query.edit_message_text(text=text, **kwargs)
        return await _remember_screen(context, edited)
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return None
        log.debug("Replacing non-text callback screen: %s", exc)
        await _delete_callback_source(query)
        sent = await context.bot.send_message(chat_id=query.message.chat_id, text=text, **kwargs)
        return await _remember_screen(context, sent)



async def _send_movie(
    update_or_query,
    context: ContextTypes.DEFAULT_TYPE,
    movie: dict[str, Any],
    telegram_id: int,
    refresh_callback: str = "menu:random",
    refresh_label: str = "🎲 یکی دیگه نشون بده",
) -> None:
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]

    try:
        details = await asyncio.to_thread(tmdb.get_movie_details, movie["id"])
    except TMDbError as exc:
        log.error("Failed to fetch movie details for id=%s: %s", movie.get("id"), exc)
        details = movie

    # Fetch providers (best-effort — a failure here shouldn't block the card)
    try:
        providers = await asyncio.to_thread(tmdb.get_movie_providers, movie["id"])
    except TMDbError:
        providers = None

    user_rating = db.get_rating(telegram_id, details["id"])
    caption = format_movie_caption(details, user_rating=user_rating, providers=providers)
    trailer_url = get_youtube_trailer(details)
    keyboard = movie_actions_keyboard(
        details["id"],
        db.is_favorite(telegram_id, details["id"]),
        db.is_watchlist(telegram_id, details["id"]),
        user_rating,
        refresh_callback=refresh_callback,
        refresh_label=refresh_label,
        trailer_url=trailer_url,
    )
    image = poster_url(details)

    chat = update_or_query.effective_chat if hasattr(update_or_query, "effective_chat") else None
    target_chat_id = chat.id if chat else update_or_query.message.chat_id

    await _delete_callback_source(update_or_query)
    # One photo (poster) with the full caption — a separate backdrop photo
    # was dropped to keep this to a single image/request per view.
    if image:
        sent = await context.bot.send_photo(
            chat_id=target_chat_id,
            photo=image,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    else:
        sent = await context.bot.send_message(
            chat_id=target_chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    await _remember_screen(context, sent)


async def _send_tv_or_anime(
    update_or_query,
    context: ContextTypes.DEFAULT_TYPE,
    item: dict[str, Any],
    media_type: str,
    refresh_action: str,
    refresh_label: str,
) -> None:
    tmdb: TMDbClient = context.bot_data["tmdb"]

    try:
        details = await asyncio.to_thread(tmdb.get_tv_details, item["id"]) if media_type in ("tv", "anime_tv") else item
    except TMDbError as exc:
        log.error("Failed to fetch TV details for id=%s: %s", item.get("id"), exc)
        details = item

    caption = format_movie_caption(details, media_type=media_type)
    keyboard = tv_actions_keyboard(details["id"], refresh_callback=refresh_action, refresh_label=refresh_label)
    image = poster_url(details)

    chat = update_or_query.effective_chat if hasattr(update_or_query, "effective_chat") else None
    target_chat_id = chat.id if chat else update_or_query.message.chat_id

    await _delete_callback_source(update_or_query)
    if image:
        sent = await context.bot.send_photo(
            chat_id=target_chat_id,
            photo=image,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    else:
        sent = await context.bot.send_message(
            chat_id=target_chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    await _remember_screen(context, sent)


async def _send_person(update_or_query, context: ContextTypes.DEFAULT_TYPE, person: dict[str, Any]) -> None:
    caption = format_person_caption(person)
    image = poster_url(person)

    chat = update_or_query.effective_chat if hasattr(update_or_query, "effective_chat") else None
    target_chat_id = chat.id if chat else update_or_query.message.chat_id

    await _delete_callback_source(update_or_query)
    if image:
        sent = await context.bot.send_photo(
            chat_id=target_chat_id,
            photo=image,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=back_to_menu_keyboard(),
        )
    else:
        sent = await context.bot.send_message(
            chat_id=target_chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=back_to_menu_keyboard(),
        )
    await _remember_screen(context, sent)


# --- Menu button handler ---

async def on_navigation_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle persistent bottom-bar buttons without treating them as searches."""
    message = update.message
    if message is None or not message.text:
        return
    action = NAVIGATION_ACTIONS.get(message.text.strip())
    if action is None:
        return

    # Navigation buttons exit any pending one-shot interaction.
    context.user_data.pop("awaiting_person_search", None)
    context.user_data.pop("awaiting_broadcast", None)

    telegram_id = update.effective_user.id
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(telegram_id)["family_mode"])
    await _delete_previous_screen(context, message.chat_id)

    try:
        if action == "home":
            sent = await message.reply_text(
                add_bot_footer(WELCOME_TEXT),
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(),
            )
        elif action == "mood":
            sent = await message.reply_text(
                add_bot_footer("🌈 <b>الان چه وایبی داری؟</b>\nیکی رو انتخاب کن تا یه فیلم متناسب پیدا کنیم:"),
                parse_mode=ParseMode.HTML,
                reply_markup=mood_keyboard(),
            )
        elif action == "search":
            sent = await message.reply_text(
                "🔎 اسم فیلم را بفرست؛ جست‌وجو را همین‌جا انجام می‌دهم.",
                reply_markup=navigation_keyboard(),
            )
        elif action == "trending":
            movies = (await asyncio.to_thread(tmdb.get_trending, "movie", "week"))[:30]
            if family_mode:
                movies = await asyncio.to_thread(tmdb.filter_family_movies, movies)
            movies = movies[:8]
            if not movies:
                sent = await message.reply_text("فعلاً فیلم ترندی پیدا نشد.")
                await _remember_screen(context, sent)
                return
            sent = await message.reply_text(
                add_bot_footer("🔥 <b>فیلم‌های ترند این هفته</b>\nبرای دیدن جزئیات، یکی را انتخاب کن:"),
                parse_mode=ParseMode.HTML,
                reply_markup=search_results_keyboard(movies, prefix="view"),
            )
        elif action in ("favorites", "watchlist"):
            context.user_data["list_type"] = action
            context.user_data["list_page"] = 0
            await _render_paginated_list(message, context, telegram_id)
        if action in ("home", "mood", "search", "trending") and 'sent' in locals():
            await _remember_screen(context, sent)
    except TMDbError as exc:
        log.error("Bottom navigation action '%s' failed: %s", action, exc)
        sent = await message.reply_text("⚠️ سرویس فیلم موقتاً در دسترس نیست. کمی بعد دوباره امتحان کن.")
        await _remember_screen(context, sent)


def _reset_pending_interaction_state(user_data: dict[str, Any], action: str) -> None:
    """Cancel stale one-shot modes when the user navigates to another menu."""
    user_data.pop("awaiting_broadcast", None)
    if action != "person":
        user_data.pop("awaiting_person_search", None)


async def on_menu_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    action = query.data.split(":", 1)[1]
    _reset_pending_interaction_state(context.user_data, action)
    await query.answer()
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id
    family_mode = bool(db.get_user_settings(telegram_id)["family_mode"])

    try:
        if action == "home":
            await _replace_callback_text(query, context, 
                add_bot_footer(WELCOME_TEXT), parse_mode=ParseMode.HTML, reply_markup=main_menu_keyboard()
            )

        elif action == "mood":
            await _replace_callback_text(query, context, 
                add_bot_footer("🌈 <b>الان چه وایبی داری؟</b>\nیکی رو انتخاب کن تا یه فیلم متناسب پیدا کنیم:"),
                parse_mode=ParseMode.HTML,
                reply_markup=mood_keyboard(),
            )

        elif action == "hidden_gem":
            movie = await asyncio.to_thread(tmdb.get_hidden_gem, family_mode)
            if movie is None:
                await _replace_callback_text(query, context, "💎 فعلاً جواهر پنهانی پیدا نکردم؛ دوباره امتحان کن.", reply_markup=back_to_menu_keyboard())
                return
            await _send_movie(query, context, movie, telegram_id, refresh_callback="menu:hidden_gem", refresh_label="💎 یکی دیگه پیدا کن")

        elif action == "help":
            await _replace_callback_text(query, context, 
                add_bot_footer(HELP_TEXT), parse_mode=ParseMode.HTML, reply_markup=back_to_menu_keyboard()
            )

        elif action == "search":
            await _replace_callback_text(query, context, 
                "🔎 اسم فیلم را بفرست تا جست‌وجو کنم.",
                reply_markup=navigation_keyboard(),
            )

        elif action == "random":
            movie = await asyncio.to_thread(tmdb.get_random_movie, family_mode)
            if movie is None:
                await _replace_callback_text(query, context, "😕 Couldn't find a movie right now, try again.")
                return
            await _send_movie(query, context, movie, telegram_id)

        elif action == "tv":
            await _replace_callback_text(query, context, 
                "📺 <b>دنیای سریال‌ها</b>\nژانر مورد علاقه‌ات را انتخاب کن:",
                parse_mode=ParseMode.HTML,
                reply_markup=series_genres_keyboard(),
            )

        elif action == "tv_random":
            show = await asyncio.to_thread(tmdb.get_random_tv, family_mode)
            if show is None:
                await _replace_callback_text(query, context, "😕 سریالی با این رده‌بندی پیدا نشد؛ ژانر دیگری را امتحان کن.")
                return
            await _send_tv_or_anime(
                query, context, show, "tv",
                refresh_action="menu:tv_random", refresh_label="🔄 سریال دیگر",
            )

        elif action == "anime":
            await _replace_callback_text(query, context, 
                "🎌 <b>دنیای انیمه</b>\nژانر مورد علاقه‌ات را انتخاب کن؛ این بخش روی سریال‌های انیمه‌ای ژاپنی تمرکز دارد:",
                parse_mode=ParseMode.HTML,
                reply_markup=anime_genres_keyboard(),
            )

        elif action == "quiz":
            pool = await asyncio.to_thread(tmdb.get_popular, random.randint(1, 10))
            if family_mode:
                pool = await asyncio.to_thread(tmdb.filter_family_movies, pool)
            pool = [item for item in pool if item.get("id") and item.get("title") and item.get("overview")]
            if len(pool) < 4:
                await _replace_callback_text(query, context, "برای این فیلتر سؤال کافی پیدا نشد؛ حالت خانوادگی را بررسی یا دوباره امتحان کن.")
                return
            options = random.sample(pool, 4)
            correct = random.choice(options)
            random.shuffle(options)
            overview = _e(correct.get("overview", ""))
            if len(overview) > 700:
                overview = overview[:697] + "..."
            year = (correct.get("release_date") or "----")[:4]
            await _replace_callback_text(query, context, 
                f"🎯 <b>چالش سینمایی</b>\nاز روی خلاصه داستان حدس بزن اسم فیلم چیست.\n\n"
                f"🧩 <b>خلاصه:</b> {overview}\n\n📅 سال انتشار: {year}\n"
                "یکی از گزینه‌ها را انتخاب کن:",
                parse_mode=ParseMode.HTML,
                reply_markup=quiz_keyboard(correct["id"], options),
            )

        elif action == "genres":
            await _replace_callback_text(query, context, "🎭 یک ژانر انتخاب کن:", reply_markup=genres_keyboard())

        elif action == "collections":
            await _replace_callback_text(query, context, "🎬 یک مجموعه انتخاب کن:", reply_markup=collections_keyboard())

        elif action == "trending":
            movies = (await asyncio.to_thread(tmdb.get_trending, "movie", "week"))[:30]
            if family_mode:
                movies = await asyncio.to_thread(tmdb.filter_family_movies, movies)
            movies = movies[:8]
            if not movies:
                await _replace_callback_text(query, context, "برای این فیلتر فیلم ترندِ دارای رده‌بندی خانوادگی پیدا نشد.")
                return
            await _replace_callback_text(query, context, 
                add_bot_footer("🔥 <b>ترندهای این هفته</b>"),
                parse_mode=ParseMode.HTML,
                reply_markup=search_results_keyboard(movies, prefix="view"),
            )

        elif action == "top_rated":
            movies = await asyncio.to_thread(tmdb.get_top_rated)
            if family_mode:
                movies = await asyncio.to_thread(tmdb.filter_family_movies, movies)
            movies = movies[:8]
            if not movies:
                await _replace_callback_text(query, context, "فیلم برتر با رده‌بندی خانوادگی پیدا نشد.")
                return
            await _replace_callback_text(query, context, 
                add_bot_footer("⭐ <b>برترین فیلم‌ها</b>"),
                parse_mode=ParseMode.HTML,
                reply_markup=search_results_keyboard(movies, prefix="view"),
            )

        elif action == "now_playing":
            movies = await asyncio.to_thread(tmdb.get_now_playing)
            if family_mode:
                movies = await asyncio.to_thread(tmdb.filter_family_movies, movies)
            movies = movies[:8]
            if not movies:
                await _replace_callback_text(query, context, "فیلم خانوادگیِ در حال اکران پیدا نشد.")
                return
            await _replace_callback_text(query, context, 
                add_bot_footer("🆕 <b>اکران‌شده‌ها</b>"),
                parse_mode=ParseMode.HTML,
                reply_markup=search_results_keyboard(movies, prefix="view"),
            )

        elif action == "upcoming":
            movies = await asyncio.to_thread(tmdb.get_upcoming)
            if family_mode:
                movies = await asyncio.to_thread(tmdb.filter_family_movies, movies)
            movies = movies[:8]
            if not movies:
                await _replace_callback_text(query, context, "فیلم خانوادگیِ به‌زودی با رده‌بندی مشخص پیدا نشد.")
                return
            await _replace_callback_text(query, context, 
                add_bot_footer("📅 <b>فیلم‌های به‌زودی</b>"),
                parse_mode=ParseMode.HTML,
                reply_markup=search_results_keyboard(movies, prefix="view"),
            )

        elif action == "favorites":
            context.user_data["list_type"] = "favorites"
            context.user_data["list_page"] = 0
            await _show_paginated_list(query, context, telegram_id)

        elif action == "watchlist":
            context.user_data["list_type"] = "watchlist"
            context.user_data["list_page"] = 0
            await _show_paginated_list(query, context, telegram_id)

        elif action == "history":
            history = db.get_search_history(telegram_id, limit=10)
            if not history:
                await _replace_callback_text(query, context, 
                    "📜 No search history yet.", reply_markup=back_to_menu_keyboard()
                )
                return
            lines = [f"• {_e(row['query'])} — <i>{row['searched_at']}</i>" for row in history]
            await _replace_callback_text(query, context, 
                "📜 <b>Recent Searches:</b>\n\n" + "\n".join(lines),
                parse_mode=ParseMode.HTML,
                reply_markup=back_to_menu_keyboard(),
            )

        elif action == "settings":
            settings = db.get_user_settings(telegram_id)
            await _replace_callback_text(query, context, 
                "⚙️ <b>Settings</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=settings_keyboard(settings["language"], settings["daily_recommendation"], settings["adult_filter"], settings["family_mode"]),
            )

        elif action == "person":
            context.user_data["awaiting_person_search"] = True
            await _replace_callback_text(query, context, 
                "🔍 نام بازیگر یا کارگردان را وارد کنید:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel", callback_data="menu:home")]]),
            )

        elif action == "stats":
            fav_count = db.count_favorites(telegram_id)
            wl_count = db.count_watchlist(telegram_id)
            rating_count = db.get_user_rating_count(telegram_id)
            avg_rating = db.get_user_avg_rating(telegram_id)
            history = db.get_search_history(telegram_id, limit=1)
            avg_str = f"{avg_rating:.1f}/10" if avg_rating else "N/A"
            last_search = history[0]["query"] if history else "N/A"
            text = (
                f"📊 <b>پروفایل سینمایی تو</b>\n\n"
                f"❤️ <b>علاقه‌مندی‌ها:</b> {fav_count}\n"
                f"📌 <b>واچ‌لیست:</b> {wl_count}\n"
                f"⭐ <b>تعداد امتیازها:</b> {rating_count}\n"
                f"📈 <b>میانگین امتیاز:</b> {avg_str}\n"
                f"🔎 <b>آخرین جست‌وجو:</b> {last_search}\n"
            )
            await _replace_callback_text(query, context, text, parse_mode=ParseMode.HTML, reply_markup=back_to_menu_keyboard())

        elif action == "export":
            favorites = db.list_favorites(telegram_id, limit=1000)
            watchlist = db.list_watchlist(telegram_id, limit=1000)
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["Type", "Movie ID", "Title"])
            for row in favorites:
                writer.writerow(["favorite", row["movie_id"], row["title"]])
            for row in watchlist:
                writer.writerow(["watchlist", row["movie_id"], row["title"]])
            data = output.getvalue().encode("utf-8")
            await _delete_callback_source(query)
            sent = await context.bot.send_document(
                chat_id=query.message.chat_id,
                document=data,
                filename="moviebot_export.csv",
                caption="📤 <b>Your exported data</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=back_to_menu_keyboard(),
            )
            await _remember_screen(context, sent)

    except TMDbError as exc:
        log.error("TMDb error in menu action '%s': %s", action, exc)
        await _replace_callback_text(query, context, "⚠️ Movie service is temporarily unavailable. Please try again shortly.")


def saved_items_keyboard(
    items: list[sqlite3.Row], page: int, total_pages: int, list_type: str
) -> InlineKeyboardMarkup:
    rows = []
    for item in items:
        title = str(item["title"])
        label = f"🎬 {title[:48]}" + ("…" if len(title) > 48 else "")
        rows.append([InlineKeyboardButton(label, callback_data=f"view:{int(item['movie_id'])}")])

    navigation = []
    if page > 0:
        navigation.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"page:{list_type}:{page - 1}"))
    navigation.append(InlineKeyboardButton(f"صفحه {page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        navigation.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"page:{list_type}:{page + 1}"))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


async def _render_paginated_list(
    message, context: ContextTypes.DEFAULT_TYPE, telegram_id: int, query=None
) -> None:
    """Render saved titles as tappable buttons rather than a plain text list."""
    db: Database = context.bot_data["db"]
    list_type = context.user_data.get("list_type", "favorites")
    page = max(0, int(context.user_data.get("list_page", 0)))

    if list_type == "favorites":
        total = db.count_favorites(telegram_id)
        items = db.list_favorites(telegram_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
        header = "❤️ <b>فیلم‌های موردعلاقه تو</b>"
        empty_text = "هنوز فیلمی به علاقه‌مندی‌ها اضافه نکردی."
    else:
        total = db.count_watchlist(telegram_id)
        items = db.list_watchlist(telegram_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
        header = "📌 <b>واچ‌لیست تو</b>"
        empty_text = "واچ‌لیستت فعلاً خالیه."

    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if not items:
        text = add_bot_footer(empty_text)
        markup = back_to_menu_keyboard()
    else:
        text = add_bot_footer(f"{header}\nبرای باز کردن جزئیات، روی اسم فیلم بزن:")
        markup = saved_items_keyboard(items, page, total_pages, list_type)

    if query is not None:
        await _replace_callback_text(query, context, text, parse_mode=ParseMode.HTML, reply_markup=markup)
    else:
        await _delete_previous_screen(context, message.chat_id)
        sent = await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        await _remember_screen(context, sent)


async def _show_paginated_list(query, context: ContextTypes.DEFAULT_TYPE, telegram_id: int) -> None:
    await _render_paginated_list(query.message, context, telegram_id, query=query)


# --- Favorite / Watchlist / Rating handlers ---


def _title_from_movie_message(message, movie_id: int) -> str:
    """Get the visible card title without making an extra TMDb request."""
    raw = (getattr(message, "caption", None) or getattr(message, "text", None) or "")
    first_line = raw.splitlines()[0].strip() if raw else ""
    for prefix in ("🎬 ", "📺 ", "🎌 "):
        if first_line.startswith(prefix):
            first_line = first_line[len(prefix):]
            break
    if first_line.endswith(")") and " (" in first_line:
        maybe_year = first_line.rsplit(" (", 1)[1][:-1]
        if len(maybe_year) == 4 and maybe_year.isdigit():
            first_line = first_line.rsplit(" (", 1)[0]
    return first_line or f"Movie #{movie_id}"


async def _refresh_movie_action_keyboard(query, db: Database, movie_id: int) -> None:
    """Reflect favorite/watchlist/rating state on the original movie card."""
    message = query.message
    markup = getattr(message, "reply_markup", None)
    if markup is None:
        return

    user_id = query.from_user.id
    is_favorite = db.is_favorite(user_id, movie_id)
    is_watchlist = db.is_watchlist(user_id, movie_id)
    rating = db.get_rating(user_id, movie_id)

    updated_rows = []
    for row in markup.inline_keyboard:
        updated_row = []
        for button in row:
            data = button.callback_data
            if data in (f"fav:{movie_id}", f"unfav:{movie_id}"):
                updated_row.append(InlineKeyboardButton(
                    "💔 حذف از علاقه‌مندی" if is_favorite else "❤️ ذخیره",
                    callback_data=f"unfav:{movie_id}" if is_favorite else f"fav:{movie_id}",
                ))
            elif data in (f"wl:{movie_id}", f"unwl:{movie_id}"):
                updated_row.append(InlineKeyboardButton(
                    "➖ حذف از واچ‌لیست" if is_watchlist else "📌 بعداً می‌بینم",
                    callback_data=f"unwl:{movie_id}" if is_watchlist else f"wl:{movie_id}",
                ))
            elif data == f"ratemenu:{movie_id}":
                updated_row.append(InlineKeyboardButton(
                    f"⭐ امتیاز شما: {rating}/10" if rating else "⭐ امتیاز بده",
                    callback_data=f"ratemenu:{movie_id}",
                ))
            else:
                updated_row.append(button)
        updated_rows.append(updated_row)

    try:
        await query.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup(updated_rows)
        )
    except Exception as exc:
        # A stale/deleted card should not break the user's save action.
        log.warning("Could not refresh movie-card buttons for movie=%s: %s", movie_id, exc)


async def on_favorite_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id
    action, movie_id_str = query.data.split(":", 1)
    movie_id = int(movie_id_str)

    if action == "fav":
        title = _title_from_movie_message(query.message, movie_id)
        added = db.add_favorite(telegram_id, movie_id, title)
        notice = "به علاقه‌مندی‌ها اضافه شد ❤️" if added else "این فیلم از قبل ذخیره شده بود."
    else:
        db.remove_favorite(telegram_id, movie_id)
        notice = "از علاقه‌مندی‌ها حذف شد 💔"

    await _refresh_movie_action_keyboard(query, db, movie_id)
    await query.answer(notice, show_alert=False)


async def on_watchlist_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id
    action, movie_id_str = query.data.split(":", 1)
    movie_id = int(movie_id_str)

    if action == "wl":
        title = _title_from_movie_message(query.message, movie_id)
        added = db.add_watchlist(telegram_id, movie_id, title)
        notice = "به واچ‌لیست اضافه شد 📌" if added else "این فیلم از قبل در واچ‌لیست بود."
    else:
        db.remove_watchlist(telegram_id, movie_id)
        notice = "از واچ‌لیست حذف شد."

    await _refresh_movie_action_keyboard(query, db, movie_id)
    await query.answer(notice, show_alert=False)


async def on_rating_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    movie_id = int(query.data.split(":", 1)[1])
    await query.edit_message_reply_markup(reply_markup=rating_keyboard(movie_id))


async def on_rating_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id

    _, movie_id_str, rating_str = query.data.split(":")
    movie_id = int(movie_id_str)
    rating = int(rating_str)

    db.add_rating(telegram_id, movie_id, rating)
    await query.answer(f"امتیاز {rating}/10 ثبت شد ⭐", show_alert=False)
    await _send_movie(query, context, {"id": movie_id}, telegram_id)


# --- Similar / Recommendations / Reviews ---

async def on_similar_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    movie_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(query.from_user.id)["family_mode"])
    try:
        similar = await asyncio.to_thread(tmdb.get_similar_movies, movie_id)
        if family_mode:
            similar = await asyncio.to_thread(tmdb.filter_family_movies, similar)
    except TMDbError as exc:
        log.error("Failed to fetch similar movies for id=%s: %s", movie_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    if not similar:
        await _replace_callback_text(query, context, "😕 مورد مشابهی پیدا نشد.")
        return

    await _replace_callback_text(query, context, 
        add_bot_footer("🧩 <b>فیلم‌های مشابه</b>"),
        parse_mode=ParseMode.HTML,
        reply_markup=search_results_keyboard(similar[:6], prefix="view"),
    )


async def on_recommendation_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    movie_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(query.from_user.id)["family_mode"])
    try:
        recs = await asyncio.to_thread(tmdb.get_movie_recommendations, movie_id)
        if family_mode:
            recs = await asyncio.to_thread(tmdb.filter_family_movies, recs)
    except TMDbError as exc:
        log.error("Failed to fetch recommendations for id=%s: %s", movie_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    if not recs:
        await _replace_callback_text(query, context, "😕 پیشنهادی پیدا نشد.")
        return

    await _replace_callback_text(query, context, 
        add_bot_footer("🎯 <b>پیشنهادهای مرتبط</b>"),
        parse_mode=ParseMode.HTML,
        reply_markup=search_results_keyboard(recs[:6], prefix="view"),
    )


async def on_reviews_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer("در حال دریافت نقدها…")
    movie_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    progress = await query.message.reply_text("⏳ دارم نقدهای این فیلم رو پیدا می‌کنم…")
    await _delete_callback_source(query)
    await _remember_screen(context, progress)

    try:
        # requests is synchronous; keep network access off Telegram's event loop.
        reviews = await asyncio.to_thread(tmdb.get_movie_reviews, movie_id)
    except Exception as exc:
        log.exception("Failed to fetch reviews for movie=%s: %s", movie_id, exc)
        await progress.edit_text(
            "⚠️ دریافت نقدها از TMDb با خطا روبه‌رو شد. کمی بعد دوباره امتحان کن.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 تلاش دوباره", callback_data=f"reviews:{movie_id}")],
                [InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")],
            ]),
        )
        return

    if not reviews:
        await progress.edit_text(
            add_bot_footer(
                "📝 <b>برای این فیلم هنوز نقدی در TMDb ثبت نشده.</b>\n"
                "این یعنی فعلاً نقدی برای نمایش وجود ندارد، نه اینکه دکمه خراب باشد."
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🌐 صفحه نقدهای TMDb", url=f"https://www.themoviedb.org/movie/{movie_id}/reviews")],
                [InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")],
            ]),
        )
        return

    selected = reviews[:3]
    # Translation runs off the asyncio event loop. If translation fails, the
    # original review remains visible and is labelled as such.
    for review in selected:
        original = review.get("content", "")
        translated = await asyncio.to_thread(translate_review_to_persian, original)
        if translated and translated != original:
            review["translated_content"] = translated
    review_text = "\n\n━━━━━━━━━━━━━━\n\n".join(
        format_review(review) for review in selected
    )
    header = f"📝 <b>نقدهای کاربران</b> · نمایش {len(selected)} نقد"
    await progress.edit_text(
        add_bot_footer(f"{header}\n\n{review_text}"),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🌐 همه نقدها در TMDb", url=f"https://www.themoviedb.org/movie/{movie_id}/reviews")],
            [InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")],
        ]),
        disable_web_page_preview=True,
    )

# --- Genre / Collection / View / Person / Page / Seasons ---

async def on_genre_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    genre_id = query.data.split(":", 1)[1]
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id
    family_mode = bool(db.get_user_settings(telegram_id)["family_mode"])

    try:
        movie = await asyncio.to_thread(tmdb.get_random_by_genre, genre_id, family_mode)
    except TMDbError as exc:
        log.error("TMDb genre discover failed for genre=%s: %s", genre_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    if movie is None:
        await _replace_callback_text(query, context, "😕 فیلمی در این ژانر پیدا نشد.")
        return

    await _send_movie(query, context, movie, telegram_id)


async def on_mood_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    mood_key = query.data.split(":", 1)[1]
    mood = MOODS.get(mood_key)
    if mood is None:
        await _replace_callback_text(query, context, "این انتخاب معتبر نیست؛ دوباره وایبت رو انتخاب کن.", reply_markup=mood_keyboard())
        return

    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(query.from_user.id)["family_mode"])
    try:
        movie = await asyncio.to_thread(
            tmdb.get_random_by_mood, mood["genres"], mood["rating"], family_mode
        )
    except TMDbError as exc:
        log.error("Mood discovery failed for mood=%s: %s", mood_key, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس فیلم موقتاً در دسترس نیست. کمی بعد دوباره امتحان کن.")
        return

    if movie is None:
        await _replace_callback_text(query, context, "برای این وایب فعلاً فیلمی پیدا نشد؛ یه حال‌وهوای دیگه رو امتحان کن.", reply_markup=mood_keyboard())
        return

    await _send_movie(
        query, context, movie, query.from_user.id,
        refresh_callback=f"mood:{mood_key}",
        refresh_label="🔁 یه پیشنهاد دیگه با همین وایب",
    )


async def on_collection_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, kind, collection_id = query.data.split(":", 2)
    tmdb: TMDbClient = context.bot_data["tmdb"]
    telegram_id = query.from_user.id

    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(telegram_id)["family_mode"])
    try:
        if kind == "company":
            movie = await asyncio.to_thread(tmdb.get_random_by_company, collection_id, family_mode)
        else:
            movie = await asyncio.to_thread(tmdb.get_random_by_crew, collection_id, family_mode)
    except TMDbError as exc:
        log.error("TMDb collection discover failed for %s=%s: %s", kind, collection_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    if movie is None:
        await _replace_callback_text(query, context, "😕 فیلمی در این مجموعه پیدا نشد.")
        return

    await _send_movie(query, context, movie, telegram_id)


async def on_view_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    movie_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]
    telegram_id = query.from_user.id

    try:
        movie = await asyncio.to_thread(tmdb.get_movie_details, movie_id)
    except TMDbError as exc:
        log.error("Failed to fetch movie details for view id=%s: %s", movie_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return
    db: Database = context.bot_data["db"]
    if db.get_user_settings(telegram_id)["family_mode"] and not _has_family_movie_rating(
        movie.get("release_dates", {}).get("results", [])
    ):
        await _replace_callback_text(query, context, 
            "🔞 این عنوان رده‌بندی تأییدشده مناسب خانواده ندارد یا اطلاعات سنی آن ثبت نشده است؛ در حالت خانوادگی نمایش داده نمی‌شود."
        )
        return

    await _send_movie(query, context, movie, telegram_id)


async def on_tv_genre_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    genre_id = query.data.split(":", 1)[1]
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(query.from_user.id)["family_mode"])
    try:
        show = await asyncio.to_thread(tmdb.get_random_tv_by_genre, genre_id, family_mode)
    except TMDbError as exc:
        log.error("TV genre discovery failed for genre=%s: %s", genre_id, exc)
        await _replace_callback_text(query, context, "⚠️ دریافت سریال‌ها موقتاً با خطا روبه‌رو شد.")
        return
    if show is None:
        await _replace_callback_text(query, context, 
            "برای این ژانر سریالی با رده‌بندی انتخاب‌شده پیدا نشد.",
            reply_markup=series_genres_keyboard(),
        )
        return
    await _send_tv_or_anime(
        query, context, show, "tv",
        refresh_action=f"tvgenre:{genre_id}",
        refresh_label="🔄 سریال بعدی از همین ژانر",
    )


async def on_anime_genre_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    genre_ids = query.data.split(":", 1)[1]
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    family_mode = bool(db.get_user_settings(query.from_user.id)["family_mode"])
    try:
        show = await asyncio.to_thread(tmdb.get_random_anime, genre_ids, family_mode)
    except TMDbError as exc:
        log.error("Anime series discovery failed for genres=%s: %s", genre_ids, exc)
        await _replace_callback_text(query, context, "⚠️ دریافت انیمه موقتاً با خطا روبه‌رو شد؛ دوباره امتحان کن.")
        return
    if show is None:
        await _replace_callback_text(query, context, 
            "برای این ژانر سریال انیمه‌ای با رده‌بندی انتخاب‌شده پیدا نشد.",
            reply_markup=anime_genres_keyboard(),
        )
        return
    await _send_tv_or_anime(
        query, context, show, "anime_tv",
        refresh_action=f"animegenre:{genre_ids}",
        refresh_label="🔄 انیمه بعدی از همین ژانر",
    )


async def on_quiz_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, correct_raw, selected_raw = query.data.split(":")
    correct_id = int(correct_raw)
    selected_id = int(selected_raw)
    if selected_id == correct_id:
        await query.answer("آفرین! جواب درست بود 🎉", show_alert=True)
    else:
        await query.answer("این گزینه درست نبود؛ جواب صحیح را در ادامه می‌بینی.", show_alert=True)
    await _send_movie(query, context, {"id": correct_id}, query.from_user.id)


async def on_view_tv_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    tv_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    try:
        show = await asyncio.to_thread(tmdb.get_tv_details, tv_id)
    except TMDbError as exc:
        log.error("Failed to fetch TV details for id=%s: %s", tv_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return
    db: Database = context.bot_data["db"]
    if db.get_user_settings(query.from_user.id)["family_mode"] and not _has_family_tv_rating(
        show.get("content_ratings", {}).get("results", [])
    ):
        await _replace_callback_text(query, context, 
            "🔞 این سریال رده‌بندی تأییدشده مناسب خانواده ندارد یا رده سنی آن مشخص نیست."
        )
        return

    await _send_tv_or_anime(query, context, show, "tv", refresh_action="menu:tv_random", refresh_label="🔄 سریال دیگر")


async def on_person_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    person_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    try:
        person = await asyncio.to_thread(tmdb.get_person_details, person_id)
    except TMDbError as exc:
        log.error("Failed to fetch person details for id=%s: %s", person_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    await _send_person(query, context, person)


async def on_page_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, list_type, page_str = query.data.split(":")
    page = int(page_str)
    context.user_data["list_type"] = list_type
    context.user_data["list_page"] = page
    await _show_paginated_list(query, context, query.from_user.id)


async def on_seasons_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    tv_id = int(query.data.split(":", 1)[1])
    tmdb: TMDbClient = context.bot_data["tmdb"]

    try:
        show = await asyncio.to_thread(tmdb.get_tv_details, tv_id)
    except TMDbError as exc:
        log.error("Failed to fetch TV seasons for id=%s: %s", tv_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    seasons = show.get("seasons", [])
    if not seasons:
        await _replace_callback_text(query, context, "😕 فصلی پیدا نشد.")
        return

    await _replace_callback_text(query, context, 
        "📂 <b>فصل‌ها:</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=seasons_keyboard(tv_id, seasons),
    )


async def on_season_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, tv_id_str, season_num_str = query.data.split(":")
    tv_id = int(tv_id_str)
    season_num = int(season_num_str)
    tmdb: TMDbClient = context.bot_data["tmdb"]

    try:
        show = await asyncio.to_thread(tmdb.get_tv_details, tv_id)
        season = await asyncio.to_thread(tmdb.get_tv_season, tv_id, season_num)
    except TMDbError as exc:
        log.error("Failed to fetch season %s for tv=%s: %s", season_num, tv_id, exc)
        await _replace_callback_text(query, context, "⚠️ سرویس موقتاً در دسترس نیست.")
        return

    caption = format_season_caption(season, show.get("name", "TV Show"))
    image = poster_url(season)

    chat = query.effective_chat
    target_chat_id = chat.id if chat else query.message.chat_id

    await _delete_callback_source(query)
    if image:
        sent = await context.bot.send_photo(
            chat_id=target_chat_id,
            photo=image,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=back_to_menu_keyboard(),
        )
    else:
        sent = await context.bot.send_message(
            chat_id=target_chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=back_to_menu_keyboard(),
        )
    await _remember_screen(context, sent)


async def on_noop_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # The page-indicator button doesn't do anything — just clear Telegram's
    # loading spinner instead of leaving it spinning forever on tap.
    await update.callback_query.answer()


async def on_settings_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    db: Database = context.bot_data["db"]
    telegram_id = query.from_user.id
    action = query.data.split(":", 1)[1]

    if action == "daily":
        settings = db.get_user_settings(telegram_id)
        new_val = 0 if settings["daily_recommendation"] else 1
        db.update_user_settings(telegram_id, daily_recommendation=new_val)
        settings = db.get_user_settings(telegram_id)
        await query.answer("تنظیمات ذخیره شد ✅", show_alert=False)
        await _replace_callback_text(query, context, 
            "⚙️ <b>تنظیمات ذخیره شد.</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_keyboard(settings["language"], settings["daily_recommendation"], settings["adult_filter"], settings["family_mode"]),
        )
    elif action == "adult":
        settings = db.get_user_settings(telegram_id)
        new_val = 0 if settings["adult_filter"] else 1
        db.update_user_settings(telegram_id, adult_filter=new_val)
        settings = db.get_user_settings(telegram_id)
        await query.answer("تنظیمات ذخیره شد ✅", show_alert=False)
        await _replace_callback_text(query, context, 
            "⚙️ <b>تنظیمات ذخیره شد.</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_keyboard(settings["language"], settings["daily_recommendation"], settings["adult_filter"], settings["family_mode"]),
        )
    elif action == "family":
        settings = db.get_user_settings(telegram_id)
        new_val = 0 if settings["family_mode"] else 1
        db.update_user_settings(telegram_id, family_mode=new_val)
        settings = db.get_user_settings(telegram_id)
        message = (
            "👨‍👩‍👧‍👦 حالت خانوادگی روشن شد؛ پیشنهادها و جست‌وجوها فقط عنوان‌های دارای رده‌بندی مناسب خانواده را نشان می‌دهند."
            if new_val else "حالت خانوادگی خاموش شد؛ فیلتر سخت‌گیرانه رده سنی برداشته شد."
        )
        await query.answer("تنظیمات ذخیره شد ✅", show_alert=False)
        await _replace_callback_text(query, context, 
            message,
            reply_markup=settings_keyboard(
                settings["language"], settings["daily_recommendation"],
                settings["adult_filter"], settings["family_mode"],
            ),
        )
    elif action == "history":
        db.clear_search_history(telegram_id)
        await query.answer("تاریخچه پاک شد 🗑", show_alert=False)
        await _replace_callback_text(query, context, "📜 تاریخچه جستجو پاک شد.", reply_markup=back_to_menu_keyboard())


# --- Text search handler ---

async def on_text_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or not update.message.text:
        return

    query_text = update.message.text.strip()
    if not query_text:
        return

    telegram_id = update.effective_user.id
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]

    # Navigation buttons take precedence over a pending broadcast. This makes
    # the bottom bar a reliable way to cancel the one-shot broadcast prompt.
    if query_text in NAVIGATION_ACTIONS:
        context.user_data.pop("awaiting_broadcast", None)
        await on_navigation_button(update, context)
        return

    # Handle admin broadcast
    if context.user_data.get("awaiting_broadcast"):
        context.user_data["awaiting_broadcast"] = False
        config: Config = context.bot_data["config"]
        if config.admin_id is None or telegram_id != config.admin_id:
            await _reply_replacing_screen(update.message, context, "⛔ Admin only.")
            return
        all_users = db.get_all_user_ids()
        sent = 0
        failed = 0
        for uid in all_users:
            try:
                await context.bot.send_message(chat_id=uid, text=query_text, parse_mode=ParseMode.HTML)
                sent += 1
            except Exception as exc:
                log.warning("Broadcast failed for user %s: %s", uid, exc)
                failed += 1
            await asyncio.sleep(0.05)  # stay comfortably under Telegram's rate limits
        await _reply_replacing_screen(
            update.message, context,
            f"📢 Broadcast complete.\n✅ Sent: {sent}\n❌ Failed: {failed}",
            reply_markup=back_to_menu_keyboard(),
        )
        return

    # Handle person search
    if context.user_data.get("awaiting_person_search"):
        context.user_data["awaiting_person_search"] = False
        try:
            data = await asyncio.to_thread(tmdb.search_person, query_text)
        except TMDbError as exc:
            log.error("Person search failed for '%s': %s", query_text, exc)
            await _reply_replacing_screen(update.message, context, "⚠️ Search is temporarily unavailable.")
            return
        people = data.get("results", [])
        if not people:
            await _reply_replacing_screen(
                update.message, context,
                f"😕 هنرمندی با نام «{query_text}» پیدا نشد.",
                reply_markup=back_to_menu_keyboard(),
            )
            return
        await _delete_previous_screen(context, update.effective_chat.id)
        sent = await update.message.reply_text(
            "🔍 <b>Search Results:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=person_results_keyboard(people),
        )
        await _remember_screen(context, sent)
        return

    # Regular movie search
    db.add_search_history(telegram_id, query_text)
    user_settings = db.get_user_settings(telegram_id)
    allow_adult = not user_settings["adult_filter"] if user_settings else False

    try:
        data = await asyncio.to_thread(tmdb.search_movies, query_text, include_adult=allow_adult)
    except TMDbError as exc:
        log.error("TMDb search failed for query='%s': %s", query_text, exc)
        await _reply_replacing_screen(update.message, context, "⚠️ Search is temporarily unavailable. Please try again shortly.")
        return

    results = data.get("results", [])
    total_pages = data.get("total_pages", 1)
    if user_settings["family_mode"]:
        results = await asyncio.to_thread(tmdb.filter_family_movies, results)

    await _delete_previous_screen(context, update.effective_chat.id)
    if not results:
        sent = await update.message.reply_text(
            f"😕 No results found for \"{query_text}\". Try a different title.",
            reply_markup=back_to_menu_keyboard(),
        )
        await _remember_screen(context, sent)
        return

    # Store search state for pagination (query stays server-side, never in
    # callback_data — see the note in search_results_keyboard).
    context.user_data["last_search_query"] = query_text

    if len(results) == 1:
        await _send_movie(update, context, results[0], telegram_id)
    else:
        sent = await update.message.reply_text(
            f"🔍 <b>Results for \"{_e(query_text)}\":</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=search_results_keyboard(results[:6], prefix="view", page=1, total_pages=min(total_pages, 10)),
        )
        await _remember_screen(context, sent)


async def on_search_page_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    page = int(query.data.split(":", 1)[1])
    query_text = context.user_data.get("last_search_query")
    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]

    if not query_text:
        await _replace_callback_text(query, context, 
            "⚠️ این جستجو منقضی شده، دوباره یک اسم فیلم بفرست.",
            reply_markup=back_to_menu_keyboard(),
        )
        return
    user_settings = db.get_user_settings(query.from_user.id)
    allow_adult = not user_settings["adult_filter"] if user_settings else False

    try:
        data = await asyncio.to_thread(tmdb.search_movies, query_text, page=page, include_adult=allow_adult)
    except TMDbError as exc:
        log.error("TMDb search page failed: %s", exc)
        await _replace_callback_text(query, context, "⚠️ Search is temporarily unavailable.")
        return

    results = data.get("results", [])
    total_pages = data.get("total_pages", 1)
    if user_settings["family_mode"]:
        results = await asyncio.to_thread(tmdb.filter_family_movies, results)

    if not results:
        await _replace_callback_text(query, context, "😕 No more results.")
        return

    await _replace_callback_text(query, context, 
        f"🔍 <b>Results for \"{_e(query_text)}\" (page {page}):</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=search_results_keyboard(results[:6], prefix="view", page=page, total_pages=min(total_pages, 10)),
    )


# --- Inline query handler ---

async def on_inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw_query = update.inline_query.query.strip()
    if not raw_query:
        return

    tmdb: TMDbClient = context.bot_data["tmdb"]
    db: Database = context.bot_data["db"]
    inline_user = update.effective_user
    settings = db.get_user_settings(inline_user.id) if inline_user else None
    family_mode = bool(settings["family_mode"]) if settings else False
    adult_filter = bool(settings["adult_filter"]) if settings else True
    allow_adult = not adult_filter and not family_mode
    articles = []

    # The "Share" button on a movie card sends "id<movie_id>" as the inline
    # query — resolve that directly instead of treating the ID as a title
    # search (which would return nothing, or the wrong movie).
    if raw_query.startswith("id") and raw_query[2:].isdigit():
        movie_id = int(raw_query[2:])
        try:
            movie = await asyncio.to_thread(tmdb.get_movie_details, movie_id)
        except TMDbError:
            movie = None
        if movie and family_mode and not _has_family_movie_rating(
            movie.get("release_dates", {}).get("results", [])
        ):
            movie = None
        if movie and adult_filter and movie.get("adult"):
            movie = None
        if movie:
            title = movie.get("title") or "Untitled"
            year = (movie.get("release_date") or "----")[:4]
            overview = movie.get("overview") or "No description."
            if len(overview) > 200:
                overview = overview[:197] + "..."
            articles.append(
                InlineQueryResultArticle(
                    id=str(movie["id"]),
                    title=f"{title} ({year})",
                    input_message_content=InputTextMessageContent(
                        message_text=add_bot_footer(f"🎬 <b>{_e(title)}</b> ({year})\n⭐ {movie.get('vote_average', 0):.1f}/10\n\n{_e(overview)}"),
                        parse_mode=ParseMode.HTML,
                    ),
                    description=overview,
                    thumbnail_url=poster_url(movie) or "",
                )
            )
        await update.inline_query.answer(articles, cache_time=300)
        return

    try:
        data = await asyncio.to_thread(
            tmdb.search_movies, raw_query, include_adult=allow_adult
        )
        results = data.get("results", [])
        if family_mode:
            results = await asyncio.to_thread(tmdb.filter_family_movies, results)
        results = results[:10]
    except TMDbError:
        return

    for movie in results:
        title = movie.get("title") or "Untitled"
        year = (movie.get("release_date") or "----")[:4]
        overview = movie.get("overview") or "No description."
        if len(overview) > 200:
            overview = overview[:197] + "..."

        articles.append(
            InlineQueryResultArticle(
                id=str(movie["id"]),
                title=f"{title} ({year})",
                input_message_content=InputTextMessageContent(
                    message_text=add_bot_footer(f"🎬 <b>{_e(title)}</b> ({year})\n⭐ {movie.get('vote_average', 0):.1f}/10\n\n{_e(overview)}"),
                    parse_mode=ParseMode.HTML,
                ),
                description=overview,
                thumbnail_url=poster_url(movie) or "",
            )
        )

    await update.inline_query.answer(articles, cache_time=300)


# --- Error handler ---

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Conflict):
        log.warning("Another instance is running with this BOT_TOKEN. Stop the other one.")
        return
    if isinstance(context.error, BadRequest) and "query is too old" in str(context.error).lower():
        log.info("Ignored an expired callback/inline query.")
        return
    log.error("Unhandled exception while processing update: %s", context.error, exc_info=context.error)
    if isinstance(update, Update):
        callback = update.callback_query
        if callback is not None:
            try:
                await callback.answer("این عملیات با خطا روبه‌رو شد.", show_alert=True)
            except Exception:
                # The callback may already have been acknowledged by its handler.
                pass
        message = update.effective_message
        if message is not None:
            try:
                await _reply_replacing_screen(
                    message, context, "⚠️ متأسفانه این بخش با خطا روبه‌رو شد. دوباره امتحان کن.",
                    reply_markup=navigation_keyboard(),
                )
            except Exception:
                log.exception("Could not send user-facing error message.")


# =========================================================================
# 11. JOBS
# =========================================================================

async def daily_recommendation_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a daily recommendation respecting each user's family filter."""
    db: Database = context.bot_data["db"]
    tmdb: TMDbClient = context.bot_data["tmdb"]
    users = db.get_users_with_daily_enabled()

    for uid in users:
        settings = db.get_user_settings(uid)
        family_mode = bool(settings["family_mode"])
        try:
            movie = await asyncio.to_thread(tmdb.get_random_movie, family_mode)
            if movie is None:
                continue
            details = await asyncio.to_thread(tmdb.get_movie_details, movie["id"])
            if family_mode and not _has_family_movie_rating(
                details.get("release_dates", {}).get("results", [])
            ):
                continue
            caption = format_movie_caption(details)
            image = poster_url(details)
            if image:
                await context.bot.send_photo(
                    chat_id=uid, photo=image, caption=caption,
                    parse_mode=ParseMode.HTML, reply_markup=back_to_menu_keyboard(),
                )
            else:
                await context.bot.send_message(
                    chat_id=uid, text=caption,
                    parse_mode=ParseMode.HTML, reply_markup=back_to_menu_keyboard(),
                )
        except Exception as exc:
            log.warning("Daily recommendation failed for user %s: %s", uid, exc)


# =========================================================================
# 12. APPLICATION BOOTSTRAP
# =========================================================================

async def post_init(application: Application) -> None:
    """Resolve the public Telegram username so posts can link back to the bot."""
    global BOT_USERNAME
    try:
        me = await application.bot.get_me()
        BOT_USERNAME = me.username or ""
        if BOT_USERNAME:
            log.info("Bot identity ready: @%s", BOT_USERNAME)
        else:
            log.warning("Bot has no public username; post footer will be omitted.")
    except Exception:
        log.exception("Could not resolve bot username; post footer will be omitted.")


async def post_shutdown(application: Application) -> None:
    """Close the TMDb HTTP session cleanly when the bot stops."""
    tmdb_client = application.bot_data.get("tmdb")
    if tmdb_client is not None:
        try:
            await asyncio.to_thread(tmdb_client.close)
        except Exception:
            log.exception("Could not close the TMDb HTTP session cleanly.")


def build_application(config: Config) -> Application:
    application = (
        Application.builder()
        .token(config.bot_token)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .pool_timeout(30)
        .get_updates_connect_timeout(30)
        .get_updates_read_timeout(30)
        .get_updates_write_timeout(30)
        .get_updates_pool_timeout(30)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    application.bot_data["config"] = config
    application.bot_data["db"] = Database(DB_PATH)
    application.bot_data["tmdb"] = TMDbClient(config.tmdb_api_key)
    if swipe is not None:
        swipe.register(application)
    else:
        log.warning("swipe module not found — /swipe command disabled")

    if post is not None:
        post.register(application)
    else:
        log.warning("post module not found — optional posting commands are disabled")

    # Commands
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("stats", cmd_stats))
    application.add_handler(CommandHandler("broadcast", cmd_broadcast))
    application.add_handler(CommandHandler("settings", cmd_settings))
    application.add_handler(CommandHandler("history", cmd_history))
    application.add_handler(CommandHandler("mystats", cmd_mystats))
    application.add_handler(CommandHandler("export", cmd_export))

    # Callbacks
    application.add_handler(CallbackQueryHandler(on_menu_button, pattern=r"^menu:"))
    application.add_handler(CallbackQueryHandler(on_favorite_button, pattern=r"^(fav|unfav):"))
    application.add_handler(CallbackQueryHandler(on_watchlist_button, pattern=r"^(wl|unwl):"))
    application.add_handler(CallbackQueryHandler(on_rating_menu, pattern=r"^ratemenu:"))
    application.add_handler(CallbackQueryHandler(on_rating_button, pattern=r"^rate:"))
    application.add_handler(CallbackQueryHandler(on_similar_button, pattern=r"^similar:"))
    application.add_handler(CallbackQueryHandler(on_recommendation_button, pattern=r"^rec:"))
    application.add_handler(CallbackQueryHandler(on_reviews_button, pattern=r"^reviews:"))
    application.add_handler(CallbackQueryHandler(on_genre_button, pattern=r"^genre:"))
    application.add_handler(CallbackQueryHandler(on_anime_genre_button, pattern=r"^animegenre:"))
    application.add_handler(CallbackQueryHandler(on_tv_genre_button, pattern=r"^tvgenre:"))
    application.add_handler(CallbackQueryHandler(on_quiz_answer, pattern=r"^quiz:"))
    application.add_handler(CallbackQueryHandler(on_mood_button, pattern=r"^mood:"))
    application.add_handler(CallbackQueryHandler(on_collection_button, pattern=r"^collection:"))
    application.add_handler(CallbackQueryHandler(on_view_button, pattern=r"^view:"))
    application.add_handler(CallbackQueryHandler(on_view_tv_button, pattern=r"^viewtv:"))
    application.add_handler(CallbackQueryHandler(on_person_button, pattern=r"^person:"))
    application.add_handler(CallbackQueryHandler(on_page_button, pattern=r"^page:"))
    application.add_handler(CallbackQueryHandler(on_search_page_button, pattern=r"^searchpage:"))
    application.add_handler(CallbackQueryHandler(on_seasons_button, pattern=r"^seasons:"))
    application.add_handler(CallbackQueryHandler(on_season_button, pattern=r"^season:"))
    application.add_handler(CallbackQueryHandler(on_noop_button, pattern=r"^noop$"))
    application.add_handler(CallbackQueryHandler(on_settings_toggle, pattern=r"^(toggle|clear):"))

    # Inline
    application.add_handler(InlineQueryHandler(on_inline_query))

    # Messages
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_search))

    # Errors
    application.add_error_handler(on_error)

    # Jobs (only if the job-queue extra / APScheduler is installed; otherwise
    # this is silently skipped instead of crashing at startup)
    job_queue = application.job_queue
    if job_queue:
        job_queue.run_repeating(
            daily_recommendation_job,
            interval=86400,
            first=3600,
            name="daily_recommendation",
        )
    else:
        log.warning(
            "JobQueue not available (install python-telegram-bot[job-queue]) "
            "— daily recommendations are disabled."
        )

    return application


def main() -> None:
    try:
        config = Config.load()
    except RuntimeError as exc:
        log.critical("Startup failed: %s", exc)
        sys.exit(1)

    log.info("Starting MovieBot v%s...", __version__)
    application = build_application(config)
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()