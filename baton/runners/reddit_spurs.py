import os
from datetime import datetime
from models import RedditSpurs
from db import Session
from utils.telegram import send_telegram_message, Channel
from enum import Enum
from logger import logger

REDDIT_CLIENT_ID = "SZTg3bGzBbFq5SP8HWqfCg"
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET")


class Flair(Enum):
    TRANSFER_NEWS = "Transfer News: Tier 1"
    INJURY_NEWS = "Injury News"


def run_reddit_spurs():
    scraper = RedditSpursScraper()
    transfer_posts = scraper.get_posts_by_flair(
        flair_name=Flair.TRANSFER_NEWS.value, limit=10
    )
    injury_posts = scraper.get_posts_by_flair(
        flair_name=Flair.INJURY_NEWS.value, limit=10
    )

    save_posts_to_db(transfer_posts + injury_posts)

    return True


def save_posts_to_db(posts: list[dict]):
    post_ids = [post["id"] for post in posts]

    with Session() as session:
        existing_posts = (
            session.query(RedditSpurs).filter(RedditSpurs.reddit_id.in_(post_ids)).all()
        )
        existing_post_ids = [post.reddit_id for post in existing_posts]

        for post in posts:
            if post["id"] in existing_post_ids:
                continue

            # send telegram message
            message = f"<b>{post['title']}</b>\n"
            message += f"👤 by u/{post['author']}\n"
            message += f"🔗 <a href='{post['permalink']}'>View on Reddit</a>"

            if post.get("url") and not post.get("is_self", False):
                message += f"\n🌐 <a href='{post['url']}'>External Link</a>"

            # Save before notifying, so a post that fails to save is never
            # re-sent on every hourly run.
            db_post = RedditSpurs(
                reddit_id=post["id"],
                title=post["title"],
                author=post["author"],
                created_date=post["created_date"],
                url=post["url"],
                permalink=post["permalink"],
            )
            session.add(db_post)
            session.commit()

            send_telegram_message(message, Channel.SPURS)


class RedditSpursScraper:
    """Scraper for r/coys subreddit posts using PRAW"""

    def __init__(self):
        # Slow to import and only needed here, so keep it out of Baton's startup
        import praw

        # Initialize PRAW Reddit instance
        self.reddit = praw.Reddit(
            client_id=REDDIT_CLIENT_ID,
            client_secret=REDDIT_CLIENT_SECRET,
            user_agent="SpursNewsBot/1.0 (by /u/your_username)",
        )
        self.subreddit = self.reddit.subreddit("coys")
        logger.info("PRAW Reddit instance initialized successfully")

    def get_newest_posts(self, limit: int = 25) -> list[dict]:
        try:
            logger.info(
                f"Fetching {limit} newest posts from r/{self.subreddit.display_name}"
            )

            posts = []
            for submission in self.subreddit.new(limit=limit):
                post = self._convert_submission_to_dict(submission)
                posts.append(post)

            logger.info(f"Successfully fetched {len(posts)} posts using PRAW")
            return posts

        except Exception as e:
            logger.error(f"Error fetching newest posts with PRAW: {e}")
            return []

    def get_posts_by_flair(self, flair_name: str, limit: int = 25) -> list[dict]:
        try:
            logger.info(
                f"Fetching {limit} posts with flair '{flair_name}' from r/{self.subreddit.display_name}"
            )

            # Search for posts with specific flair
            search_query = f'flair:"{flair_name}"'
            posts = []

            for submission in self.subreddit.search(
                search_query, sort="new", limit=limit
            ):
                post = self._convert_submission_to_dict(submission)
                posts.append(post)

            logger.info(
                f"Successfully fetched {len(posts)} posts with flair '{flair_name}' using PRAW"
            )
            return posts

        except Exception as e:
            logger.error(
                f"Error fetching posts with flair '{flair_name}' using PRAW: {e}"
            )
            return []

    def _convert_submission_to_dict(self, submission) -> dict:
        """Convert PRAW submission object to dictionary format"""
        return {
            "id": submission.id,
            "title": submission.title,
            "author": str(submission.author) if submission.author else "deleted",
            "created_date": datetime.fromtimestamp(submission.created_utc).isoformat(),
            "url": submission.url,
            "permalink": f"https://reddit.com{submission.permalink}",
        }
