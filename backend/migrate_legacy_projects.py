"""Deliberate CLI migration utility for assigning legacy unowned repositories to a user.

Usage:
    python migrate_legacy_projects.py --list
    python migrate_legacy_projects.py --project-id <id> --owner-email <user@example.com>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

from api.auth import normalize_and_validate_email, utc_now_iso
from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.schemas import RepositoryRecord
from api.security import project_subpaths, safe_repo_dir, validate_repo_id


def list_legacy_projects(storage_dir: Path) -> list[str]:
    legacy_root = storage_dir / "repositories"
    if not legacy_root.is_dir():
        return []
    return sorted(p.name for p in legacy_root.iterdir() if p.is_dir())


def migrate_project(
    *,
    config: APIConfig,
    db: MongoDatabaseManager,
    project_id: str,
    owner_email: str,
) -> str:
    valid_id = validate_repo_id(project_id)
    legacy_dir = config.storage_dir / "repositories" / valid_id
    if not legacy_dir.is_dir():
        raise SystemExit(f"Legacy repository directory not found: {legacy_dir}")

    norm_email = normalize_and_validate_email(owner_email)
    user_doc = db.users.find_one({"email": norm_email})
    if not user_doc:
        raise SystemExit(f"Target MongoDB user '{norm_email}' not found. Register the account first.")

    owner_id = str(user_doc["_id"])
    dest_dir = safe_repo_dir(config.storage_dir, valid_id, owner_id=owner_id)
    if dest_dir.exists():
        raise SystemExit(f"Destination already exists: {dest_dir}")

    sub = project_subpaths(dest_dir)
    for path in sub.values():
        path.mkdir(parents=True, exist_ok=True)

    meta_file = legacy_dir / "metadata.json"
    raw_meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.is_file() else {}

    # Copy structured artifacts safely without deleting legacy source until verified
    for src_rel, dest_path in [
        ("source", sub["repository"]),
        ("analysis.json", sub["analysis"] / "analysis.json"),
        ("scanned_files.json", sub["analysis"] / "scanned_files.json"),
        ("graph.json", sub["graphs"] / "graph.json"),
        ("quality.json", sub["quality"] / "quality.json"),
    ]:
        src = legacy_dir / src_rel
        if src.is_dir():
            shutil.copytree(src, dest_path, dirs_exist_ok=True)
        elif src.is_file():
            shutil.copy2(src, dest_path)

    legacy_idx = legacy_dir / "index"
    if legacy_idx.is_dir():
        shutil.copytree(legacy_idx, sub["indexes"], dirs_exist_ok=True)

    now = utc_now_iso()
    rec = RepositoryRecord.model_validate(
        {
            **raw_meta,
            "repo_id": valid_id,
            "owner_id": owner_id,
            "name": raw_meta.get("name", valid_id),
            "source_type": raw_meta.get("source_type", "github"),
            "storage_reference": f"users/{owner_id}/projects/{valid_id}",
            "created_at": raw_meta.get("created_at", now),
            "updated_at": now,
        }
    )

    from api.storage import RepositoryStore

    store = RepositoryStore(config, db)
    store.save_repository(rec)
    shutil.rmtree(legacy_dir)
    return f"Migrated '{valid_id}' cleanly to user '{norm_email}' ({owner_id})."


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate unowned legacy CodeDNA projects.")
    parser.add_argument("--list", action="store_true", help="List legacy unowned project directories.")
    parser.add_argument("--project-id", help="Legacy project ID to assign.")
    parser.add_argument("--owner-email", help="Target registered user email.")
    args = parser.parse_args()

    cfg = APIConfig.from_env()
    if args.list:
        found = list_legacy_projects(cfg.storage_dir)
        print(json.dumps({"legacy_projects": found}, indent=2))
        return

    if not args.project_id or not args.owner_email:
        parser.error("Provide --list or both --project-id and --owner-email.")

    db = MongoDatabaseManager(cfg)
    db.ensure_indexes()
    try:
        print(migrate_project(config=cfg, db=db, project_id=args.project_id, owner_email=args.owner_email))
    finally:
        db.close()


if __name__ == "__main__":
    main()
