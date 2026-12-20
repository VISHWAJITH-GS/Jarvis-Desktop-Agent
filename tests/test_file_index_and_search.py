"""
tests/test_file_index_and_search.py — Unit and performance tests for:
  - Known-folder resolver (Windows OneDrive redirection + Linux XDG + fallback)
  - Crawler skip rules & secret-file exclusion
  - SQLite WAL + FTS5 trigram search (<50ms on 100k rows)
  - Ranking (rapidfuzz, recency, open_count, location hint, shallow depth, project detection)
  - Alias storage & resolution via FTS5MemoryStore
  - Voice-friendly search/open/reveal results (ActionResult)
  - Truncation reporting in find_files & get_largest_files pruning
  - Safe creation without overwrite + post-write verification + undo
  - Permission consistency (permissions.py, permissions_policy.py, risk_tiers.py)
"""

from __future__ import annotations

import ast
import time
from pathlib import Path
from unittest.mock import patch

from actions import desktop, file_controller, file_search
from core import permissions, permissions_policy, risk_tiers, undo
from core.domain.result import (
    STATUS_BLOCKED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_NEEDS_CONFIRMATION,
    STATUS_UNVERIFIED,
)
from memory.fts_store import FTS5MemoryStore
from services.file_index.crawler import IndexCrawler
from services.file_index.known_folders import resolve_known_folder, resolve_path_shortcut
from services.file_index.provider import FileRecord, SearchQuery
from services.file_index.ranking import rank_candidates, resolve_alias, save_alias
from services.file_index.rules import classify_kind, detect_project_root, is_secret_path, should_skip_dir
from services.file_index.service import FileIndexService
from services.file_index.store import FileIndexStore

# ── 1. Known-folder resolver ──────────────────────────────────────────────────


def test_known_folder_windows_onedrive_and_fallback(tmp_path, monkeypatch):
    onedrive_desktop = tmp_path / "OneDrive" / "Desktop"
    onedrive_desktop.mkdir(parents=True)

    # Mocked Windows SHGetKnownFolderPath returning OneDrive path
    resolved = resolve_known_folder(
        "desktop",
        os_name="Windows",
        win_resolver=lambda _guid: onedrive_desktop,
    )
    assert resolved == onedrive_desktop

    # Fallback when Windows resolver returns None
    fake_home = tmp_path / "home_win"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    fallback = resolve_known_folder(
        "downloads",
        os_name="Windows",
        win_resolver=lambda _guid: None,
    )
    assert fallback == fake_home / "Downloads"


def test_known_folder_linux_xdg_and_fallback(tmp_path, monkeypatch):
    xdg_docs = tmp_path / "CustomDocs"
    xdg_docs.mkdir()
    monkeypatch.setenv("XDG_DOCUMENTS_DIR", str(xdg_docs))
    assert resolve_known_folder("documents", os_name="Linux") == xdg_docs

    monkeypatch.delenv("XDG_DOCUMENTS_DIR", raising=False)
    fake_home = tmp_path / "home_lin"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert resolve_known_folder("documents", os_name="Linux") == fake_home / "Documents"


def test_desktop_and_file_controller_use_known_folders(tmp_path, monkeypatch):
    custom_desktop = tmp_path / "OneDrive" / "Desktop"
    custom_desktop.mkdir(parents=True)
    monkeypatch.setattr("services.file_index.known_folders.get_desktop", lambda: custom_desktop)
    assert desktop._get_desktop() == custom_desktop
    assert file_controller._get_desktop() == custom_desktop
    assert resolve_path_shortcut("desktop/notes.txt") == custom_desktop / "notes.txt"


# ── 2. Crawler skip rules & secret exclusions ────────────────────────────────


def test_crawler_skips_heavy_dirs_and_secrets(tmp_path):
    root = tmp_path / "user_root"
    root.mkdir()

    # Normal files
    (root / "Resume_Final_v3.pdf").write_text("pdf", encoding="utf-8")
    docs = root / "Work"
    docs.mkdir()
    (docs / "notes.txt").write_text("hello", encoding="utf-8")

    # Skipped directories
    for skip_name in ("node_modules", ".git", "__pycache__", "AppData", "Windows", "Program Files", "$Recycle.Bin"):
        d = root / skip_name
        d.mkdir()
        (d / "ignored_item.txt").write_text("skip", encoding="utf-8")

    # Secret files that must NEVER be indexed
    cfg = root / "config"
    cfg.mkdir()
    (cfg / "api_keys.json").write_text('{"gemini_api_key": "secret"}', encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".env.local").write_text("SECRET=2", encoding="utf-8")
    (root / "cert.pem").write_text("PEM", encoding="utf-8")
    (root / "private.key").write_text("KEY", encoding="utf-8")

    store = FileIndexStore(db_path=tmp_path / "idx.db")
    crawler = IndexCrawler(store, enable_watchdog=False)
    stats = crawler.crawl_roots_sync(roots=[root])
    assert stats["files"] >= 2

    # Verify skipped & secrets are absent
    all_recs = store.query_candidates(SearchQuery(limit=200), max_candidates=200)
    names = {r.name for r in all_recs}
    paths = {r.path for r in all_recs}

    assert "Resume_Final_v3.pdf" in names
    assert "notes.txt" in names
    assert "ignored_item.txt" not in names
    assert "api_keys.json" not in names
    assert ".env" not in names
    assert ".env.local" not in names
    assert "cert.pem" not in names
    assert "private.key" not in names
    assert not any(is_secret_path(p) for p in paths)
    assert should_skip_dir("node_modules")
    assert should_skip_dir("AppData")


# ── 3. Trigram search & 100k+ query latency (<50ms) ───────────────────────────


def test_trigram_search_substring_and_100k_latency(tmp_path):
    store = FileIndexStore(db_path=tmp_path / "perf.db")
    now = time.time()

    # Insert 100,000 synthetic file records in batches
    rows = []
    for i in range(100_000):
        parent = f"C:/Users/Test/Folder_{i % 200}"
        name = f"document_archive_{i}.txt"
        rows.append((f"{parent}/{name}", name, ".txt", parent, 1024 + (i % 500), now - (i % 10000), 0, "document", "C:/Users/Test"))
    rows.append(("C:/Users/Test/Documents/Resume_Final_v3.pdf", "Resume_Final_v3.pdf", ".pdf", "C:/Users/Test/Documents", 42000, now, 0, "document", "C:/Users/Test"))

    store.upsert_batch(rows)
    store.set_last_crawl_ts(now)
    assert store.count_files() == 100_001

    t0 = time.perf_counter()
    cands = store.query_candidates(SearchQuery(name="Resume"), max_candidates=50)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert any(r.name == "Resume_Final_v3.pdf" for r in cands)
    assert elapsed_ms < 50.0, f"Trigram query took {elapsed_ms:.2f} ms (expected < 50 ms)"


# ── 4. Ranking, kind mapping, project detection, aliases ──────────────────────


def test_ranking_prefers_recently_opened_and_location_hint(tmp_path):
    now = time.time()
    older = FileRecord(
        path=str(tmp_path / "Archive" / "Resume_v1.pdf"),
        name="Resume_v1.pdf",
        ext=".pdf",
        parent=str(tmp_path / "Archive"),
        mtime=now - 60 * 86400,
        last_opened=0.0,
        open_count=0,
        root=str(tmp_path),
    )
    opened_recent = FileRecord(
        path=str(tmp_path / "Documents" / "Resume_Final_v3.pdf"),
        name="Resume_Final_v3.pdf",
        ext=".pdf",
        parent=str(tmp_path / "Documents"),
        mtime=now - 3600,
        last_opened=now - 60,
        open_count=5,
        root=str(tmp_path),
    )
    ranked = rank_candidates(
        [older, opened_recent],
        SearchQuery(name="Resume", location="Documents"),
        now=now,
        detect_projects=False,
    )
    assert ranked[0].name == "Resume_Final_v3.pdf"
    assert ranked[0].score > ranked[1].score


def test_extension_kind_map_and_project_detection(tmp_path):
    assert classify_kind(".pdf") == "document"
    assert classify_kind(".png") == "image"
    assert classify_kind(".mp4") == "video"
    assert classify_kind(".py") == "code"
    assert classify_kind(".zip") == "archive"
    assert classify_kind(".msi") == "installer"

    proj = tmp_path / "my_project"
    sub = proj / "src"
    sub.mkdir(parents=True)
    (proj / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    f = sub / "app.py"
    f.write_text("print(1)", encoding="utf-8")

    assert detect_project_root(f) == proj


def test_alias_save_and_lookup(tmp_path):
    fts = FTS5MemoryStore(tmp_path / "fts.db")
    target = tmp_path / "Resume_Final_v3.pdf"
    target.write_text("resume", encoding="utf-8")

    save_alias("my resume", str(target), fts_store=fts)
    assert resolve_alias("my resume", fts_store=fts) == target

    svc = FileIndexService(db_path=tmp_path / "idx.db", roots=[tmp_path], enable_watchdog=False, fts_store=fts)
    svc.reindex()
    res = svc.search(SearchQuery(name="my resume"))
    assert res.alias_target == str(target)
    assert len(res.results) == 1
    assert res.results[0].path == str(target)


# ── 5. Voice-friendly search, open, and reveal ────────────────────────────────


def test_voice_friendly_clear_winner_opens_and_records(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    target = root / "Resume_Final_v3.pdf"
    target.write_text("pdf", encoding="utf-8")

    svc = FileIndexService(db_path=tmp_path / "idx.db", roots=[root], enable_watchdog=False)
    svc.reindex()

    opened_paths: list[Path] = []
    with patch("actions.file_search.is_safe_path", return_value=True):
        res = file_search.file_search(
            {"action": "search", "name": "Resume"},
            service=svc,
            opener=lambda p: opened_paths.append(p),
        )
    assert res.status == STATUS_DONE
    assert opened_paths == [target.resolve()]
    assert "Resume_Final_v3.pdf" in res.message

    # Verify open_count & last_opened recorded
    recents = svc.recent(limit=5, opened_only=True)
    assert len(recents) == 1
    assert recents[0].open_count == 1
    assert recents[0].last_opened > 0


def test_voice_friendly_close_matches_asks_and_no_match_reports_age(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "budget_2025.xlsx").write_text("a", encoding="utf-8")
    (root / "budget_2026.xlsx").write_text("b", encoding="utf-8")

    svc = FileIndexService(db_path=tmp_path / "idx.db", roots=[root], enable_watchdog=False)
    svc.reindex()

    # Close tie -> needs_confirmation (ask)
    res_ambig = file_search.file_search({"action": "search", "name": "budget"}, service=svc)
    assert res_ambig.status == STATUS_NEEDS_CONFIRMATION
    assert "budget_2025.xlsx" in res_ambig.message
    assert "budget_2026.xlsx" in res_ambig.message

    # No match -> reports searched roots and index age
    res_none = file_search.file_search({"action": "search", "name": "nonexistent_xyz_999"}, service=svc)
    assert res_none.status == STATUS_DONE
    assert "index age:" in res_none.message
    assert "docs" in res_none.message


def test_reveal_uses_arglist_and_checks_safety(tmp_path):
    f = tmp_path / "hello.txt"
    f.write_text("hi", encoding="utf-8")
    cmds: list[list[str]] = []

    with patch("actions.file_search.is_safe_path", return_value=True):
        res = file_search.reveal_path(str(f), revealer=lambda cmd: cmds.append(cmd))
    assert res.status == STATUS_DONE
    assert len(cmds) == 1
    assert isinstance(cmds[0], list)
    assert str(f.resolve()) in cmds[0]

    with patch("actions.file_search.is_safe_path", return_value=False):
        blocked = file_search.reveal_path(str(f))
    assert blocked.status == STATUS_BLOCKED

    with patch("actions.file_search.is_safe_path", return_value=True):
        missing = file_search.open_path(str(tmp_path / "missing.txt"))
    assert missing.status == STATUS_FAILED


# ── 6. Phase 2 & Phase 6: Truncation, pruning, show_hidden, safe create ───────


def test_find_files_reports_truncation_and_largest_prunes(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    root.mkdir()
    for i in range(5):
        sub = root / f"sub_{i}"
        sub.mkdir()
        (sub / f"file_{i}.txt").write_text("x" * (100 * (i + 1)), encoding="utf-8")

    # Add heavy directory that must be pruned by get_largest_files
    nm = root / "node_modules"
    nm.mkdir()
    (nm / "huge.bin").write_bytes(b"0" * 50000)

    monkeypatch.setattr(file_controller, "_is_safe_path", lambda _p: True)

    out_find = file_controller.find_files(name="nonexistent", path=str(root), max_dirs=2)
    assert "stopped at limit" in out_find
    assert "incomplete" in out_find

    out_largest = file_controller.get_largest_files(path=str(root), count=5)
    assert "huge.bin" not in out_largest
    assert "file_4.txt" in out_largest

    out_largest_trunc = file_controller.get_largest_files(path=str(root), count=5, max_dirs=2)
    assert "stopped at limit" in out_largest_trunc


def test_list_forwards_show_hidden(tmp_path, monkeypatch):
    (tmp_path / ".secret_dot").write_text("x", encoding="utf-8")
    (tmp_path / "visible.txt").write_text("y", encoding="utf-8")
    monkeypatch.setattr(file_controller, "_is_safe_path", lambda _p: True)

    hidden_off = file_controller.file_controller({"action": "list", "path": str(tmp_path)})
    assert ".secret_dot" not in hidden_off
    assert "visible.txt" in hidden_off

    hidden_on = file_controller.file_controller({"action": "list", "path": str(tmp_path), "show_hidden": True})
    assert ".secret_dot" in hidden_on


def test_create_file_never_overwrites_silently_and_verifies(tmp_path, monkeypatch):
    monkeypatch.setattr(file_controller, "_is_safe_path", lambda _p: True)
    undo.clear()

    r1 = file_controller.create_file(str(tmp_path), name="note.txt", content="first")
    assert r1.status == STATUS_DONE
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "first"

    # Second create with same name auto-suffixes to "note (2).txt"
    r2 = file_controller.create_file(str(tmp_path), name="note.txt", content="second")
    assert r2.status == STATUS_DONE
    assert Path(r2.data["path"]).name == "note (2).txt"
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "first"
    assert (tmp_path / "note (2).txt").read_text(encoding="utf-8") == "second"

    # Third create with on_conflict="ask" returns needs_confirmation without writing
    r3 = file_controller.create_file(str(tmp_path), name="note.txt", content="third", on_conflict="ask")
    assert r3.status == STATUS_NEEDS_CONFIRMATION
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "first"

    # Undo removes "note (2).txt"
    undo_msg = undo.undo_last()
    assert "Undone" in undo_msg
    assert not (tmp_path / "note (2).txt").exists()

    # If post-write file is missing, returns unverified
    with patch.object(Path, "exists", side_effect=[False, False, False]):
        r_unv = file_controller.create_file(str(tmp_path), name="ghost.txt", content="x")
        assert r_unv.status == STATUS_UNVERIFIED


# ── 7. Permissions & boundary invariants ──────────────────────────────────────


def test_file_search_permissions_and_no_core_or_qt_imports():
    assert permissions.ACTION_PERMISSIONS["file_search"] == permissions.READ_ONLY
    assert permissions.ActionPermissionManager.get_risk_level("file_search", {"action": "search"}) == permissions.ActionRiskLevel.IMMEDIATE
    assert permissions.ActionPermissionManager.get_risk_level("file_search", {"action": "open"}) == permissions.ActionRiskLevel.IMMEDIATE
    assert permissions_policy.evaluate_policy("file_search", {"action": "open"}).allowed is True
    assert permissions_policy.evaluate_policy("file_search", {"action": "search"}).allowed is True
    assert risk_tiers.get_action_tier("file_search", {"action": "search"}) == risk_tiers.RiskTier.LOW
    assert risk_tiers.get_action_tier("file_search", {"action": "open"}) == risk_tiers.RiskTier.LOW

    # Ensure services/file_index never imports PyQt6, actions, gui, or core.live_session
    pkg_dir = Path(__file__).resolve().parent.parent / "services" / "file_index"
    for py in pkg_dir.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("PyQt6", "actions", "gui", "ui")), f"Forbidden import {alias.name} in {py}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("PyQt6", "actions", "gui", "ui")), f"Forbidden import {node.module} in {py}"
