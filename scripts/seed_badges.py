#!/usr/bin/env python3
"""
Prefora Badges Seeder
=====================
Idempotently checks whether all default platform badges exist in PostgreSQL
and creates any missing badges with their images.

Designed to be safe to run automatically on application startup (e.g., Railway
deploys, multi-worker/multi-replica boots) as well as manually from the CLI.

Uses ``DEFAULT_BADGES`` from ``modules.badges.service`` as the single source of truth.

Usage:
    # Check existing badges and create any missing ones with their images:
    python scripts/seed_badges.py

    # Also update existing badges (title, description, image, points, active status):
    python scripts/seed_badges.py --sync

    # Upload local badge images (<badge_code>.png|jpg|jpeg|webp|svg) to S3 and seed:
    python scripts/seed_badges.py --images-dir ./assets/badges --sync

    # Preview what would change without modifying the database or S3:
    python scripts/seed_badges.py --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import logging
import mimetypes
import sys
from pathlib import Path
from typing import Any

# Ensure workspace root is importable when invoked as `python scripts/seed_badges.py`
WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

SUPPORTED_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".svg")

logger = logging.getLogger("seed_badges")


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def find_local_badge_image(images_dir: Path, badge_code: str) -> Path | None:
    """Finds a local image file matching `<badge_code>.<ext>` inside `images_dir`."""
    for ext in SUPPORTED_IMAGE_EXTENSIONS:
        candidate = images_dir / f"{badge_code}{ext}"
        if candidate.is_file():
            return candidate
    return None


async def resolve_badge_images(
    specs: list[dict[str, Any]],
    images_dir: Path | None,
    s3_folder: str,
    dry_run: bool,
) -> tuple[dict[str, str], set[str]]:
    """
    Returns `(image_urls, overridden_codes)` where `image_urls` maps `badge_code -> image_url`.

    When `images_dir` is provided, any matching local image file `<code>.<ext>`
    is uploaded to S3 at `<s3_folder>/<code>.<ext>` (unless `dry_run` is True)
    and its S3 URL is used. Badges without a local override keep their default URL.
    """
    image_urls: dict[str, str] = {
        spec["code"]: spec.get("image", "") for spec in specs
    }
    overridden_codes: set[str] = set()

    if images_dir is None:
        return image_urls, overridden_codes

    if not images_dir.is_dir():
        raise FileNotFoundError(f"Images directory not found: {images_dir}")

    from modules.upload.service import UploadService

    upload_service = UploadService()
    folder_clean = s3_folder.strip("/").strip()

    for spec in specs:
        code = spec["code"]
        local_path = find_local_badge_image(images_dir, code)
        if local_path is None:
            logger.warning(
                "No local image found for badge '%s' in %s; keeping default image URL.",
                code,
                images_dir,
            )
            continue

        key = f"{folder_clean}/{local_path.name}" if folder_clean else local_path.name
        s3_url = upload_service._generate_s3_url(key)

        if dry_run:
            logger.info(
                "[DRY RUN] Would upload %s -> s3://%s/%s (%s)",
                local_path,
                upload_service.bucket_name,
                key,
                s3_url,
            )
            image_urls[code] = s3_url
            overridden_codes.add(code)
            continue

        if not upload_service.access_key_id or not upload_service.secret_key or not upload_service.bucket_name:
            raise RuntimeError(
                "AWS S3 credentials (AWS_ACCESS_KEY_ID, AWS_SECRET_KEY, AWS_BUCKET_NAME) "
                "must be configured to upload local badge images."
            )

        data = local_path.read_bytes()
        if not data:
            raise ValueError(f"Badge image file is empty: {local_path}")

        content_type, _ = mimetypes.guess_type(local_path.name)
        content_type = content_type or "application/octet-stream"

        logger.info("Uploading %s -> s3://%s/%s ...", local_path, upload_service.bucket_name, key)
        await asyncio.to_thread(upload_service._upload_sync, data, key, content_type)
        logger.info("Uploaded badge image for '%s': %s", code, s3_url)
        image_urls[code] = s3_url
        overridden_codes.add(code)

    return image_urls, overridden_codes


async def seed_badges_in_session(
    session: Any,
    *,
    sync: bool = False,
    image_urls: dict[str, str] | None = None,
    overridden_codes: set[str] | None = None,
    dry_run: bool = False,
    _retry_on_conflict: bool = True,
) -> list[dict[str, str]]:
    """
    Checks existing badges in a single query first, then creates any missing default
    badges (and backfills missing codes/images or restores soft-deleted ones).

    Safe for concurrent startup (e.g., Railway rolling deploys / multiple workers):
    handles unique-constraint race conditions gracefully.
    """
    from sqlalchemy import or_, select
    from sqlalchemy.exc import IntegrityError

    from models.badge_model import Badge
    from modules.badges.service import DEFAULT_BADGES

    resolved_images = image_urls or {spec["code"]: spec.get("image", "") for spec in DEFAULT_BADGES}
    overrides = overridden_codes or set()

    # 1. Check all default badges up front in one query (including soft-deleted rows
    #    to respect unique constraints on badge.code and badge.title).
    codes = [spec["code"] for spec in DEFAULT_BADGES]
    titles = [spec["title"] for spec in DEFAULT_BADGES]
    existing_rows = list(
        (
            await session.execute(
                select(Badge).where(or_(Badge.code.in_(codes), Badge.title.in_(titles)))
            )
        )
        .scalars()
        .all()
    )
    by_code = {b.code: b for b in existing_rows if b.code}
    by_title = {b.title: b for b in existing_rows if b.title}

    results: list[dict[str, str]] = []
    has_changes = False

    # 2. Create missing badges and backfill/sync existing ones as needed.
    for spec in DEFAULT_BADGES:
        code: str = spec["code"]
        title: str = spec["title"]
        description: str = spec["description"]
        image: str = resolved_images.get(code, spec.get("image", ""))
        points_required: int = spec["points_required"]
        is_active: bool = spec["is_active"]

        badge = by_code.get(code) or by_title.get(title)

        if badge is None:
            if not dry_run:
                badge = Badge(
                    code=code,
                    title=title,
                    description=description,
                    image=image,
                    points_required=points_required,
                    is_active=is_active,
                )
                session.add(badge)
            has_changes = True
            results.append({"code": code, "title": title, "status": "created", "image": image})
            continue

        changes: list[str] = []

        if badge.isDeleted:
            if not dry_run:
                badge.isDeleted = False
                badge.deleted_at = None
            changes.append("restored")

        if not badge.code:
            if not dry_run:
                badge.code = code
            changes.append("code")

        if sync or code in overrides or not (badge.image or "").strip():
            if badge.image != image and image:
                if not dry_run:
                    badge.image = image
                changes.append("image")

        if sync:
            if badge.code != code:
                if not dry_run:
                    badge.code = code
                changes.append("code")
            if badge.title != title:
                if not dry_run:
                    badge.title = title
                changes.append("title")
            if badge.description != description:
                if not dry_run:
                    badge.description = description
                changes.append("description")
            if badge.points_required != points_required:
                if not dry_run:
                    badge.points_required = points_required
                changes.append("points_required")
            if badge.is_active != is_active:
                if not dry_run:
                    badge.is_active = is_active
                changes.append("is_active")

        if changes:
            if not dry_run:
                badge.updated_at = datetime.now(timezone.utc)
            has_changes = True
            status = f"updated ({', '.join(dict.fromkeys(changes))})"
        else:
            status = "unchanged"

        results.append(
            {
                "code": code,
                "title": title,
                "status": status,
                "image": image if "image" in changes else (badge.image or image),
            }
        )

    if not has_changes:
        logger.info("All %d default badges already exist; skipping seeding.", len(results))
        return results

    if not dry_run:
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if not _retry_on_conflict:
                raise
            logger.warning(
                "Concurrent badge seeding detected during startup; re-checking existing badges."
            )
            return await seed_badges_in_session(
                session,
                sync=sync,
                image_urls=resolved_images,
                overridden_codes=overrides,
                dry_run=dry_run,
                _retry_on_conflict=False,
            )

    return results


async def seed_badges(
    *,
    sync: bool = False,
    images_dir: Path | None = None,
    s3_folder: str = "badges",
    dry_run: bool = False,
    verbose: bool = False,
) -> list[dict[str, str]]:
    """Standalone entry point: ensures the badge table exists and seeds all default badges."""
    from dotenv import load_dotenv
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    load_dotenv(WORKSPACE_ROOT / ".env")

    from common.config import settings

    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not configured. Set DATABASE_URL or configure .env.")

    # Import all models so SQLAlchemy relationships/mappers are registered
    import models  # noqa: F401
    from models.badge_model import Badge
    from modules.badges.service import DEFAULT_BADGES

    image_urls, overridden_codes = await resolve_badge_images(
        specs=DEFAULT_BADGES,
        images_dir=images_dir,
        s3_folder=s3_folder,
        dry_run=dry_run,
    )

    seed_engine = create_async_engine(
        settings.database_url,
        echo=verbose,
        pool_pre_ping=True,
    )
    session_factory = async_sessionmaker(
        bind=seed_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    try:
        if not dry_run:
            async with seed_engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Badge.__table__.create(sync_conn, checkfirst=True)
                )

        async with session_factory() as session:
            return await seed_badges_in_session(
                session,
                sync=sync,
                image_urls=image_urls,
                overridden_codes=overridden_codes,
                dry_run=dry_run,
            )
    finally:
        await seed_engine.dispose()


def print_summary(results: list[dict[str, str]], dry_run: bool) -> None:
    prefix = "[DRY RUN] " if dry_run else ""
    print(f"\n{prefix}Badge Seeder Summary ({len(results)} badge(s)):")
    print("-" * 100)
    for row in results:
        print(f"  {row['code']:<18} | {row['title']:<26} | {row['status']:<22} | {row['image']}")
    print("-" * 100)

    created = sum(1 for r in results if r["status"] == "created")
    updated = sum(1 for r in results if r["status"].startswith("updated"))
    unchanged = sum(1 for r in results if r["status"] == "unchanged")
    print(f"{prefix}Done: {created} created, {updated} updated, {unchanged} unchanged.\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed all default Prefora badges with their images into the database."
    )
    parser.add_argument(
        "--sync",
        "--update",
        dest="sync",
        action="store_true",
        help="Update existing badges (title, description, image, points_required, is_active) to match DEFAULT_BADGES.",
    )
    parser.add_argument(
        "--images-dir",
        type=Path,
        default=None,
        help="Optional directory of local badge images (<badge_code>.png|jpg|jpeg|webp|svg) to upload to S3 before seeding.",
    )
    parser.add_argument(
        "--s3-folder",
        default="badges",
        help="S3 folder prefix used when uploading local images with --images-dir (default: badges).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be created/updated/uploaded without writing to the database or S3.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose debug and SQLAlchemy query logging.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(verbose=args.verbose)

    try:
        results = asyncio.run(
            seed_badges(
                sync=args.sync,
                images_dir=args.images_dir,
                s3_folder=args.s3_folder,
                dry_run=args.dry_run,
                verbose=args.verbose,
            )
        )
    except Exception as exc:
        logger.error("Badge seeding failed: %s", exc)
        return 1

    print_summary(results, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
