"""Tests for the shared per-file index core (:mod:`palace.index.core`).

These exercise the core functions directly against a bootstrapped
``sqlite3.Connection`` + ``FakeEmbedder`` — the same logic the daemon's
:class:`palace.index.writer.WriterWorker` and the synchronous
:mod:`palace.index.build` walker both call. The headline
``test_writer_and_core_yield_identical_rows`` proves the writer queue
path and a direct core call agree row-for-row.
"""

from __future__ import annotations

import queue
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import sqlite_vec

from palace.index._errors import IndexError as PalaceIndexError
from palace.index.config import EMBED_DIM, prepare_chunks_db_path
from palace.index.core import (
    FilePlan,
    IndexOutcome,
    _delete_fts_chunks,
    _delete_rows,
    _insert_fts_chunk,
    _stored_path,
    commit_plan,
    compact_index,
    delete_path,
    index_one,
    plan_one,
    plan_text_source,
)
from palace.index.embedder_config import resolve_identity
from palace.index.enrich import scored_text
from palace.index.schema import indexed_watch_roots, init_db, verify_fts_rowid_map
from palace.index.writer import WriterWorker, _Sentinel, _WorkItem
from tests.conftest import UNLOADABLE_FRONTMATTER_VALUES

from .conftest import FakeEmbedder


def _open(store: Path) -> sqlite3.Connection:
    """Open + bootstrap a chunks DB connection with sqlite-vec loaded."""
    conn = sqlite3.connect(str(prepare_chunks_db_path(store)), isolation_level=None)
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    init_db(conn, store=store)
    return conn


def _noop_log(_line: str) -> None:
    return None


def _isolated(tmp_store: Path, tmp_watch_root: Path, name: str) -> tuple[Path, Path]:
    """A fresh store and watch root for an absorbed family, beside the fixture's own."""
    store = tmp_store / name
    root = tmp_watch_root.parent / f"{name}-watch"
    store.mkdir()
    root.mkdir()
    return store, root


def _store_of(conn: sqlite3.Connection) -> Path:
    """The store a ``_open`` connection was bootstrapped from."""
    return Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent.parent


def _index_kind(
    *,
    file_kind: str,
    conn: sqlite3.Connection,
    embedder: FakeEmbedder,
    path: Path,
    watch_root: Path,
    verbose: bool = False,
    log: Callable[[str], None] = _noop_log,
) -> IndexOutcome:
    store = _store_of(conn)
    return index_one(
        conn=conn,
        embedder=embedder,
        identity=resolve_identity(store),
        file_kind=file_kind,
        change_kind="created",
        path=path,
        watch_root=watch_root,
        store=store,
        verbose=verbose,
        log=log,
    )


def _index_markdown(**kwargs: Any) -> IndexOutcome:
    return _index_kind(file_kind="markdown", **kwargs)


def _index_jsonl(**kwargs: Any) -> IndexOutcome:
    return _index_kind(file_kind="jsonl", **kwargs)


def _index_code(**kwargs: Any) -> IndexOutcome:
    return _index_kind(file_kind="code", **kwargs)


def _index_text(**kwargs: Any) -> IndexOutcome:
    return _index_kind(file_kind="text", **kwargs)


def test_index_markdown_through_core_inserts_chunks(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
    capsys: pytest.CaptureFixture[str],
) -> None:
    note = tmp_watch_root / "notes.md"
    note.write_text("## A\nbody A\n## B\nbody B\n## C\nbody C\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        outcome = _index_markdown(
            conn=conn,
            embedder=embedder,
            path=note,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        chunks_n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        vec_n = conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]
        fts_n = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        ids_chunks = {row[0] for row in conn.execute("SELECT chunk_id FROM chunks")}
        ids_vec = {row[0] for row in conn.execute("SELECT chunk_id FROM chunks_vec")}
        ids_fts = {row[0] for row in conn.execute("SELECT chunk_id FROM chunks_fts")}
    finally:
        conn.close()
    assert chunks_n == 3
    assert vec_n == 3
    assert fts_n == 3
    assert ids_chunks == ids_vec == ids_fts
    assert outcome == IndexOutcome(kind="markdown", new=3, embedded=3)

    _assert_markdown_input_reconstruction(
        tmp_store / "reconstruction", tmp_watch_root, FakeEmbedder()
    )
    _assert_unloadable_frontmatter_indexes_body(tmp_store, tmp_watch_root, capsys)


def _assert_unloadable_frontmatter_indexes_body(
    tmp_store: Path, tmp_watch_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Front matter that cannot be loaded indexes the body with empty front matter.

    Covers every loader failure class; a valid note beside them keeps its
    front matter.
    """
    store, root = _isolated(tmp_store, tmp_watch_root, "unloadable-frontmatter")
    unloadable = {
        f"unloadable-{index}.md": f"date: {value}"
        for index, value in enumerate(UNLOADABLE_FRONTMATTER_VALUES)
    }
    for name, frontmatter in unloadable.items():
        (root / name).write_text(f"---\n{frontmatter}\n---\n## Body\n{name} body\n", "utf-8")
    (root / "good.md").write_text("---\ndate: 2026-02-28\n---\n## Body\ngood body\n", "utf-8")
    capsys.readouterr()
    conn = _open(store)
    try:
        for name in (*unloadable, "good.md"):
            outcome = _index_markdown(
                conn=conn, embedder=FakeEmbedder(), path=root / name, watch_root=root
            )
            assert outcome == IndexOutcome(kind="markdown", new=1, embedded=1)
        rows = {
            path: (body, frontmatter_json)
            for path, body, frontmatter_json in conn.execute(
                "SELECT path, body, frontmatter_json FROM chunks"
            )
        }
    finally:
        conn.close()
    stderr_lines = capsys.readouterr().err.splitlines()
    for name in unloadable:
        assert rows[name] == (f"## Body\n{name} body", None)
        named = [
            line
            for line in stderr_lines
            if "malformed-frontmatter" in line and f"path={root / name} " in line
        ]
        assert len(named) == 1
    assert rows["good.md"] == ("## Body\ngood body", '{"date":"2026-02-28"}')
    assert sum("malformed-frontmatter" in line for line in stderr_lines) == len(unloadable)


def _assert_markdown_input_reconstruction(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "notes.md"
    note.write_text("## Decision\nbody bytes\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        path_str, heading, body = conn.execute(
            "SELECT path, heading, body FROM chunks WHERE kind = 'markdown'"
        ).fetchone()
        import hashlib
        from dataclasses import replace

        from palace.index import read_file_vectors

        # The default remains readable without an optional supplied-input table.
        conn.execute("DROP TABLE chunk_embedding_inputs")
        snapshot = read_file_vectors(
            conn=conn,
            watch_root=tmp_watch_root,
            path="notes.md",
            expected_identity=resolve_identity(tmp_store),
        )
        assert snapshot is not None
        assert embedder.last_batch is not None
        assert (
            snapshot.chunks[0].input_sha256
            == hashlib.sha256(embedder.last_batch[0].encode()).hexdigest()
        )
        full = plan_one(
            conn=conn,
            file_kind="markdown",
            change_kind="created",
            path=note,
            watch_root=tmp_watch_root,
            full=True,
            log=_noop_log,
        )
        with pytest.raises(PalaceIndexError, match="complete breadcrumb"):
            commit_plan(
                conn=conn,
                plan=replace(full, embed_inputs=("body alone",)),
                embeddings=[[0.0] * EMBED_DIM],
                identity=resolve_identity(tmp_store),
                log=_noop_log,
            )
    finally:
        conn.close()
    assert embedder.last_batch == [scored_text(path=path_str, heading=heading, body=body)]


def _assert_markdown_file_hash_short_circuit_is_noop(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "notes.md"
    note.write_text("## A\nbody A\n## B\nbody B\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        after_first = embedder.call_count
        outcome = _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
    finally:
        conn.close()
    assert outcome.noop is True
    assert outcome.noop_reason == "file-hash-unchanged"
    assert embedder.call_count == after_first


def test_index_markdown_single_section_change_reembeds_only_that_section(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "notes.md"
    note.write_text("## A\nbody A\n## B\nbody B\n## C\nbody C\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        before = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT section_index, chunk_id FROM chunks WHERE path = ?", ("notes.md",)
            )
        }
        note.write_text("## A\nbody A\n## B\nbody B CHANGED\n## C\nbody C\n", encoding="utf-8")
        outcome = _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        after = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT section_index, chunk_id FROM chunks WHERE path = ?", ("notes.md",)
            )
        }
    finally:
        conn.close()
    assert outcome == IndexOutcome(kind="markdown", changed=1, unchanged=2, embedded=1)
    assert after[0] == before[0]
    assert after[2] == before[2]
    assert after[1] != before[1]

    _assert_markdown_file_hash_short_circuit_is_noop(
        *_isolated(tmp_store, tmp_watch_root, "short-circuit"), FakeEmbedder()
    )


def test_index_jsonl_through_core_append_only(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    log_path = tmp_watch_root / "events.jsonl"
    log_path.write_bytes(b'{"a":1}\n{"b":2}\n')
    conn = _open(tmp_store)
    try:
        _index_jsonl(
            conn=conn, embedder=embedder, path=log_path, watch_root=tmp_watch_root, log=_noop_log
        )
        before = [
            row[0]
            for row in conn.execute(
                "SELECT chunk_id FROM chunks WHERE kind='jsonl' ORDER BY section_index"
            )
        ]
        with log_path.open("ab") as fh:
            fh.write(b'{"c":3}\n')
        outcome = _index_jsonl(
            conn=conn, embedder=embedder, path=log_path, watch_root=tmp_watch_root, log=_noop_log
        )
        after = [
            row[0]
            for row in conn.execute(
                "SELECT chunk_id FROM chunks WHERE kind='jsonl' ORDER BY section_index"
            )
        ]
    finally:
        conn.close()
    assert len(before) == 2
    assert len(after) == 3
    assert after[:2] == before
    assert outcome.new == 1
    assert outcome.embedded == 1

    _assert_jsonl_input_reconstruction(tmp_store / "reconstruction", tmp_watch_root, FakeEmbedder())


def _assert_jsonl_input_reconstruction(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    log_path = tmp_watch_root / "events.jsonl"
    log_path.write_bytes(b'{"a":1}\n{"b":2}\n')
    conn = _open(tmp_store)
    try:
        _index_jsonl(
            conn=conn, embedder=embedder, path=log_path, watch_root=tmp_watch_root, log=_noop_log
        )
        rows = conn.execute(
            "SELECT path, heading, body FROM chunks WHERE kind = 'jsonl' ORDER BY section_index"
        ).fetchall()
    finally:
        conn.close()
    assert embedder.last_batch == [
        scored_text(path=path_str, heading=heading, body=body) for path_str, heading, body in rows
    ]


def test_index_code_through_core(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    src = tmp_watch_root / "script.py"
    src.write_text("def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        outcome = _index_code(
            conn=conn, embedder=embedder, path=src, watch_root=tmp_watch_root, log=_noop_log
        )
        headings = [
            row[0]
            for row in conn.execute(
                "SELECT heading FROM chunks WHERE kind='code' ORDER BY section_index"
            )
        ]
    finally:
        conn.close()
    assert headings == ["alpha", "beta"]
    assert outcome.kind == "code"
    assert outcome.new == 2
    assert outcome.embedded == 2

    _assert_code_input_reconstruction(tmp_store / "reconstruction", tmp_watch_root, FakeEmbedder())


def _assert_code_input_reconstruction(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    src = tmp_watch_root / "sample.rs"
    src.write_text('fn alpha() {\n    println!("alpha");\n}\n', encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_code(
            conn=conn,
            embedder=embedder,
            path=src,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        path_str, heading, body = conn.execute(
            "SELECT path, heading, body FROM chunks WHERE kind = 'code'"
        ).fetchone()
    finally:
        conn.close()
    assert embedder.last_batch == [scored_text(path=path_str, heading=heading, body=body)]


def test_index_text_through_core(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "random.txt"
    note.write_text("a quick captured note\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        outcome = _index_text(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        n = conn.execute("SELECT COUNT(*) FROM chunks WHERE kind='text'").fetchone()[0]
    finally:
        conn.close()
    assert n == 1
    assert outcome.kind == "text"
    assert outcome.embedded == 1

    _assert_text_input_reconstruction(tmp_store / "reconstruction", tmp_watch_root, FakeEmbedder())


def _assert_text_input_reconstruction(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "random.txt"
    note.write_text("a quick captured note\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_text(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        path_str, heading, body = conn.execute(
            "SELECT path, heading, body FROM chunks WHERE kind = 'text'"
        ).fetchone()
    finally:
        conn.close()
    assert embedder.last_batch == [scored_text(path=path_str, heading=heading, body=body)]


def test_index_text_refuses_binary_bytes(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "garbage.txt"
    note.write_bytes(b"\x00" * 5000)
    logs: list[str] = []
    log: Callable[[str], None] = logs.append
    conn = _open(tmp_store)
    try:
        outcome = _index_text(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=log
        )
        n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        conn.close()
    assert n == 0
    assert outcome.noop is True
    assert embedder.call_count == 0
    assert any("kind=binary" in line and "non-printable-bytes" in line for line in logs)


def test_delete_path_through_core_drops_all_tables(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    log_path = tmp_watch_root / "events.jsonl"
    log_path.write_bytes(b'{"a":1}\n{"b":2}\n')
    conn = _open(tmp_store)
    try:
        _index_jsonl(
            conn=conn, embedder=embedder, path=log_path, watch_root=tmp_watch_root, log=_noop_log
        )
        before = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        outcome = delete_path(conn=conn, watch_root=str(tmp_watch_root), path_str="events.jsonl")
        counts = {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE watch_root = ? AND path = ?",
                (str(tmp_watch_root), "events.jsonl"),
            ).fetchone()[0]
            for table in ("chunks", "files", "jsonl_cursors")
        }
        vec_n = conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]
        fts_n = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    finally:
        conn.close()
    assert before == 2
    assert outcome == IndexOutcome(kind="deleted", removed=2)
    assert counts == {"chunks": 0, "files": 0, "jsonl_cursors": 0}
    assert vec_n == 0
    assert fts_n == 0

    _assert_delete_path_keys_on_relative_path(
        *_isolated(tmp_store, tmp_watch_root, "relative-delete"), FakeEmbedder()
    )


def test_index_one_spurious_delete_guard(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    note = tmp_watch_root / "notes.md"
    note.write_text("## A\nbody A\n## B\nbody B\n", encoding="utf-8")
    logs: list[str] = []
    conn = _open(tmp_store)
    identity = resolve_identity(tmp_store)
    try:
        index_one(
            conn=conn,
            embedder=embedder,
            identity=identity,
            file_kind="markdown",
            change_kind="created",
            path=note,
            watch_root=tmp_watch_root,
            store=tmp_store,
            log=logs.append,
        )
        before = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        # The file still exists on disk — a ``deleted`` event must be a
        # no-op (the tempfile-rename guard).
        assert note.exists()
        outcome = index_one(
            conn=conn,
            embedder=embedder,
            identity=identity,
            file_kind="markdown",
            change_kind="deleted",
            path=note,
            watch_root=tmp_watch_root,
            store=tmp_store,
            log=logs.append,
        )
        after = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        conn.close()
    assert before > 0
    assert after == before
    assert outcome.noop is True
    assert outcome.noop_reason == "path-still-exists"
    assert any("skip-delete" in line and "reason=path-still-exists" in line for line in logs)


def _run_writer(store: Path, watch_root: Path, note: Path, *, file_kind: str) -> None:
    """Drive one path through the public ``WriterWorker`` queue."""
    embedder = FakeEmbedder()
    work_queue: queue.Queue[_WorkItem | _Sentinel] = queue.Queue()
    completions: list[_WorkItem] = []
    worker = WriterWorker(
        store=store,
        embedder=embedder,
        identity=resolve_identity(store),
        work_queue=work_queue,
        on_completed=completions.append,
    )
    worker.start()
    try:
        work_queue.put(
            _WorkItem(
                change_kind="created",
                path=note,
                watch_root=watch_root,
                file_kind=file_kind,
            )
        )
        deadline = time.monotonic() + 2.0
        while not completions and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        worker.stop()


def test_writer_and_core_yield_identical_relative_rows(
    tmp_path: Path,
    tmp_watch_root: Path,
) -> None:
    """The daemon's writer and a direct core call agree row-for-row.

    The compared ``path`` values are watch-root-relative (Phase 3.2);
    both modes store the same relative identity and the same chunk-ids.
    """
    body = "## A\nbody A\n## B\nbody B CHANGED\n## C\nbody C\n"
    note = tmp_watch_root / "notes.md"
    note.write_text(body, encoding="utf-8")

    store_writer = tmp_path / "store-writer"
    store_writer.mkdir()
    store_core = tmp_path / "store-core"
    store_core.mkdir()

    # DB-A: drive the public WriterWorker queue path.
    _run_writer(store_writer, tmp_watch_root, note, file_kind="markdown")

    # DB-B: a direct core call against a second store.
    conn = _open(store_core)
    try:
        _index_markdown(
            conn=conn,
            embedder=FakeEmbedder(),
            path=note,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
    finally:
        conn.close()

    select = (
        "SELECT chunk_id, path, body, body_hash, kind, section_index, window_index "
        "FROM chunks ORDER BY chunk_id"
    )
    conn_a = _open(store_writer)
    try:
        rows_a = list(conn_a.execute(select))
    finally:
        conn_a.close()
    conn_b = _open(store_core)
    try:
        rows_b = list(conn_b.execute(select))
    finally:
        conn_b.close()
    assert rows_a == rows_b
    assert len(rows_a) == 3
    # The stored ``path`` (column index 1) is watch-root-relative.
    assert {row[1] for row in rows_a} == {"notes.md"}


def test_core_stores_watch_root_relative_path(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    """``chunks.path`` / ``files.path`` are watch-root-relative; ``watch_root`` absolute."""
    notes_dir = tmp_watch_root / "notes"
    notes_dir.mkdir()
    note = notes_dir / "a.md"
    note.write_text("## A\nbody A\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        chunk_path = conn.execute("SELECT DISTINCT path FROM chunks").fetchone()[0]
        chunk_watch_root = conn.execute("SELECT DISTINCT watch_root FROM chunks").fetchone()[0]
        files_path = conn.execute("SELECT DISTINCT path FROM files").fetchone()[0]
    finally:
        conn.close()
    assert chunk_path == "notes/a.md"
    assert files_path == "notes/a.md"
    assert not chunk_path.startswith(("/", "~"))
    assert chunk_watch_root == str(tmp_watch_root)

    _assert_stored_path_refuses_path_outside_watch_root()


def test_core_chunk_id_includes_watch_root(
    tmp_path: Path,
    embedder: FakeEmbedder,
) -> None:
    """Identical content under two roots → different ids; re-index → stable ids."""
    body = "## A\nbody A\n## B\nbody B\n"

    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "a.md").write_text(body, encoding="utf-8")
    (root_b / "a.md").write_text(body, encoding="utf-8")

    store_a = tmp_path / "store-a"
    store_a.mkdir()
    store_b = tmp_path / "store-b"
    store_b.mkdir()

    conn_a = _open(store_a)
    try:
        _index_markdown(
            conn=conn_a, embedder=embedder, path=root_a / "a.md", watch_root=root_a, log=_noop_log
        )
        ids_a = {row[0] for row in conn_a.execute("SELECT chunk_id FROM chunks")}
        # Re-index the same root: chunk-ids are stable (file-hash short-circuit
        # leaves them untouched, and a forced re-derivation would match).
        _index_markdown(
            conn=conn_a, embedder=embedder, path=root_a / "a.md", watch_root=root_a, log=_noop_log
        )
        ids_a_again = {row[0] for row in conn_a.execute("SELECT chunk_id FROM chunks")}
    finally:
        conn_a.close()

    conn_b = _open(store_b)
    try:
        _index_markdown(
            conn=conn_b, embedder=embedder, path=root_b / "a.md", watch_root=root_b, log=_noop_log
        )
        ids_b = {row[0] for row in conn_b.execute("SELECT chunk_id FROM chunks")}
    finally:
        conn_b.close()

    # (a) Identical relative path + bytes under two different absolute
    # roots → DIFFERENT chunk-ids (the watch_root salt).
    assert ids_a.isdisjoint(ids_b)
    # (b) Within one root, re-index → stable chunk-ids.
    assert ids_a == ids_a_again

    _assert_indexed_watch_roots_bounded(tmp_path / "watch-root-lookup")


_DISTINCT_WATCH_ROOTS = "SELECT DISTINCT watch_root FROM chunks"


def _insert_chunk_rows(conn: sqlite3.Connection, watch_root: str, count: int) -> None:
    """Insert ``count`` bare ``chunks`` rows under ``watch_root``."""
    offset = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.executemany(
        "INSERT INTO chunks (chunk_id, path, watch_root, kind, section_index, window_index, "
        "heading_depth, body, body_hash, wikilinks_json, tags_json, dataview_fields_json, "
        "embeds_json, ingest_time) "
        "VALUES (?, ?, ?, 'markdown', 0, 0, 0, '', '', '[]', '[]', '[]', '[]', '')",
        [(f"c{offset + i}", f"n{offset + i}.md", watch_root) for i in range(count)],
    )


def _vm_steps(conn: sqlite3.Connection, run: Callable[[], object]) -> int:
    """Count the SQLite virtual-machine steps ``run`` executes on ``conn``."""
    steps = 0

    def tick() -> int:
        nonlocal steps
        steps += 1
        return 0

    conn.set_progress_handler(tick, 1)
    try:
        run()
    finally:
        conn.set_progress_handler(None, 1)
    return steps


def _assert_indexed_watch_roots_bounded(store: Path) -> None:
    """The skip-scan equals ``SELECT DISTINCT`` and does not grow with chunk count."""
    store.mkdir()
    conn = _open(store)
    try:
        assert indexed_watch_roots(conn) == []
        roots = ["/a", "/a/b", "/A", "/\u00e4", "/a b"]
        for root in roots:
            _insert_chunk_rows(conn, root, 3)
        distinct = [row[0] for row in conn.execute(_DISTINCT_WATCH_ROOTS)]
        assert indexed_watch_roots(conn) == sorted(distinct) == sorted(roots)

        conn.execute("DELETE FROM chunks")
        _insert_chunk_rows(conn, "/only", 200)
        small = _vm_steps(conn, lambda: indexed_watch_roots(conn))
        small_distinct = _vm_steps(conn, lambda: conn.execute(_DISTINCT_WATCH_ROOTS).fetchall())
        _insert_chunk_rows(conn, "/only", 3800)
        assert indexed_watch_roots(conn) == ["/only"]
        large = _vm_steps(conn, lambda: indexed_watch_roots(conn))
        large_distinct = _vm_steps(conn, lambda: conn.execute(_DISTINCT_WATCH_ROOTS).fetchall())
    finally:
        conn.close()
    assert small == large
    assert large_distinct > 10 * small_distinct


def _assert_stored_path_refuses_path_outside_watch_root() -> None:
    """``_stored_path`` raises ``IndexError`` for a path outside the root."""
    with pytest.raises(PalaceIndexError) as exc:
        _stored_path(Path("/tmp/elsewhere/x.md"), Path("/tmp/root"))
    message = str(exc.value)
    assert "/tmp/elsewhere/x.md" in message
    assert "/tmp/root" in message


def _assert_delete_path_keys_on_relative_path(
    tmp_store: Path,
    tmp_watch_root: Path,
    embedder: FakeEmbedder,
) -> None:
    """Deleting by the relative key drops rows; deleting by the absolute is a no-op."""
    note = tmp_watch_root / "a.md"
    note.write_text("## A\nbody A\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=embedder, path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        # Deleting by the absolute path string is a no-op (the stored key
        # is relative).
        noop = delete_path(conn=conn, watch_root=str(tmp_watch_root), path_str=str(note))
        still_there = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        # Deleting by the relative key drops the rows.
        dropped = delete_path(conn=conn, watch_root=str(tmp_watch_root), path_str="a.md")
        gone = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        conn.close()
    assert noop.removed == 0
    assert still_there > 0
    assert dropped.removed == still_there
    assert gone == 0


def _assert_supplied_inputs_and_snapshots(store: Path, root: Path) -> None:
    import hashlib
    from dataclasses import replace

    from palace.index import (
        EmbeddingRepresentation,
        FileVectorSnapshot,
        read_file_vectors,
        with_embedding_inputs,
    )
    from palace.index.build import build
    from palace.index.embedder_config import EmbedderConfig, save_embedder_config
    from palace.writer_lock import WriterLockTimeout, writer_lock

    representation = EmbeddingRepresentation(
        "literal-sections-v1", "fake-v1", "markdown-v1", "closing-heading-v1"
    )
    save_embedder_config(
        store,
        EmbedderConfig("ollama", "qwen3-embedding:8b", EMBED_DIM, representation=representation),
    )
    identity = resolve_identity(store)
    calls: list[str] = []

    def embed(text: str) -> list[float]:
        calls.append(text)
        axis = 0 if text == "shared body" else 2 if "shared second" in text else 1
        return [1.0 if i == axis else 0.0 for i in range(EMBED_DIM)]

    def reuse_body(
        observed: FileVectorSnapshot,
        current: FileVectorSnapshot,
        inputs: tuple[str, ...],
    ) -> list[tuple[float, ...]]:
        # Caller-side admission: these two rows are body; the last row is a name.
        if current.identity != identity or current.view_sha256 != observed.view_sha256:
            raise ValueError("donor view changed")
        if tuple(row.input_sha256 for row in current.chunks[:2]) != tuple(
            hashlib.sha256(text.encode()).hexdigest() for text in inputs
        ):
            raise ValueError("ordered body inputs differ")
        return [row.vector for row in current.chunks[:2]]

    with writer_lock(store, operation="synthetic composition", timeout=0):
        with (
            pytest.raises(WriterLockTimeout),
            writer_lock(store, operation="competing writer", timeout=0),
        ):
            pytest.fail("a second writer entered the donor/publication interval")
        conn = _open(store)
        try:

            def read(name: str, **limits: Any) -> Any:
                return read_file_vectors(
                    conn=conn, watch_root=root, path=name, expected_identity=identity, **limits
                )

            assert read("absent.md") is None
            snapshots: list[FileVectorSnapshot] = []
            for name, title in (
                ("donor.md", "Original"),
                ("a/dest.md", "Destination"),
                ("b/dest.md", "Destination"),
            ):
                note = root / name
                note.parent.mkdir(exist_ok=True)
                note.write_text(f"shared body\n\n## Shared section\nshared second\n\n# {title}\n")
                ordinary = plan_one(
                    conn=conn,
                    file_kind="markdown",
                    change_kind="created",
                    path=note,
                    watch_root=root,
                    full=True,
                    log=_noop_log,
                )
                plan = with_embedding_inputs(
                    ordinary,
                    representation=representation,
                    inputs=[row.body for row in ordinary.rows],
                )
                assert plan.rows == ordinary.rows and plan.chunk_ids == ordinary.chunk_ids
                assert len(plan.rows) == 3
                digest = hashlib.sha256(plan.embed_inputs[0].encode()).hexdigest()
                if snapshots:
                    donor = snapshots[0]
                    assert donor.identity == identity and donor.chunks[0].input_sha256 == digest
                    calls_before = list(calls)
                    for bad_inputs in (
                        tuple(reversed(plan.embed_inputs[:2])),
                        ordinary.embed_inputs[:2],
                    ):
                        bad = with_embedding_inputs(
                            ordinary,
                            representation=representation,
                            inputs=(*bad_inputs, plan.embed_inputs[-1]),
                        )
                        assert bad.convention == plan.convention
                        with pytest.raises(ValueError, match="ordered body inputs differ"):
                            reuse_body(donor, read("donor.md"), bad.embed_inputs[:2])
                        assert read(name) is None and calls == calls_before
                    vectors = [
                        *reuse_body(donor, read("donor.md"), plan.embed_inputs[:2]),
                        embed(plan.embed_inputs[-1]),
                    ]
                else:
                    vectors = [embed(text) for text in plan.embed_inputs]
                with pytest.raises(PalaceIndexError, match="representation does not match"):
                    commit_plan(
                        conn=conn,
                        plan=replace(plan, convention=ordinary.convention),
                        embeddings=vectors,
                        identity=identity,
                        log=_noop_log,
                    )
                with pytest.raises(PalaceIndexError, match="explicit identity"):
                    commit_plan(
                        conn=conn, plan=plan, embeddings=vectors, identity=None, log=_noop_log
                    )
                with pytest.raises(PalaceIndexError, match="dimension and finite"):
                    commit_plan(
                        conn=conn,
                        plan=plan,
                        embeddings=[[float("nan")] * EMBED_DIM] * 3,
                        identity=identity,
                        log=_noop_log,
                    )
                commit_plan(
                    conn=conn, plan=plan, embeddings=vectors, identity=identity, log=_noop_log
                )
                snapshot = read(name)
                assert snapshot is not None and len(snapshot.chunks) == 3
                assert snapshot.chunks[0].input_sha256 == digest
                assert [row.vector for row in snapshot.chunks] == [tuple(v) for v in vectors]
                assert snapshot == read(name)
                assert not any(
                    set(plan.chunk_ids) & {row.chunk.chunk_id for row in old.chunks}
                    for old in snapshots
                )
                snapshots.append(snapshot)
            assert calls == [
                "shared body",
                "## Shared section\nshared second",
                "# Original",
                "# Destination",
                "# Destination",
            ]
            donor = snapshots[0]
            assert (
                donor.chunks[0].input_sha256
                != hashlib.sha256(b"donor.md\n\nshared body").hexdigest()
            )
            for axis in ("convention", "implementation", "chunker", "name_policy"):
                changed = replace(representation, **{axis: "different"})
                with pytest.raises(PalaceIndexError, match="embedding-identity mismatch"):
                    read_file_vectors(
                        conn=conn,
                        watch_root=root,
                        path="donor.md",
                        expected_identity=replace(identity, convention=changed.marker),
                    )
            for limits in ({"max_chunks": 1}, {"max_bytes": 1}, {"max_bytes": 20000}):
                with pytest.raises(PalaceIndexError, match="bounds"):
                    read("donor.md", **limits)
            conn.execute("UPDATE index_meta SET value=? WHERE key='embed_model'", ("x" * 70000,))
            with pytest.raises(PalaceIndexError, match="bounds"):
                read("donor.md", max_bytes=65536)
            conn.execute("UPDATE index_meta SET value=? WHERE key='embed_model'", (identity.model,))
            assert read("donor.md", max_bytes=65536) == donor
            for name in ("../donor.md", "/donor.md", "a//dest.md", "."):
                with pytest.raises(PalaceIndexError, match="normalized relative"):
                    read(name)
            conn.execute("BEGIN")
            conn.execute("UPDATE chunks SET body='uncommitted' WHERE path='donor.md'")
            with pytest.raises(PalaceIndexError, match="idle connection"):
                read("donor.md")
            assert conn.in_transaction
            conn.rollback()
            assert read("donor.md") == donor

            cid = donor.chunks[0].chunk.chunk_id
            for table, column, key, original, corrupt_value, message in (
                ("chunks", "body", cid, "shared body", "tampered", "integrity"),
                ("files", "sections_json", "donor.md", donor.file.sections_json, "[]", "manifest"),
                (
                    "chunk_embedding_inputs",
                    "input_sha256",
                    cid,
                    donor.chunks[0].input_sha256,
                    "bad",
                    "input digest",
                ),
            ):
                key_column = "path" if table == "files" else "chunk_id"
                sql = f"UPDATE {table} SET {column}=? WHERE {key_column}=?"
                conn.execute(sql, (corrupt_value, key))
                with pytest.raises(PalaceIndexError, match=message):
                    read("donor.md")
                conn.execute(sql, (original, key))
            blob = conn.execute(
                "SELECT embedding FROM chunks_vec WHERE chunk_id=?", (cid,)
            ).fetchone()[0]
            conn.execute("DELETE FROM chunks_vec WHERE chunk_id=?", (cid,))
            with pytest.raises(PalaceIndexError, match="missing or wrong-width"):
                read("donor.md")
            conn.execute("INSERT INTO chunks_vec VALUES (?, ?)", (cid, blob))
            conn.execute(
                "UPDATE files SET last_indexed_at='changed observation' WHERE path='donor.md'"
            )
            changed_view = read("donor.md")
            assert changed_view.identity == donor.identity
            calls_before = list(calls)
            with pytest.raises(ValueError, match="donor view changed"):
                reuse_body(donor, changed_view, plan.embed_inputs[:2])
            assert calls == calls_before and read("a/dest.md") == snapshots[1]
            conn.execute(
                "UPDATE files SET last_indexed_at=? WHERE path='donor.md'",
                (donor.file.last_indexed_at,),
            )
            assert read("donor.md") == donor

            # A fault after vector insertion rolls back replacement and input evidence together.
            before = {
                table: conn.execute(f"SELECT * FROM {table}").fetchall()
                for table in (
                    "files",
                    "chunks",
                    "chunks_vec",
                    "chunks_fts",
                    "chunks_fts_rows",
                    "chunk_embedding_inputs",
                )
            }
            conn.execute(
                "CREATE TEMP TRIGGER fail_evidence BEFORE INSERT ON chunk_embedding_inputs "
                "BEGIN SELECT RAISE(ABORT, 'evidence fault'); END"
            )
            with pytest.raises(sqlite3.IntegrityError, match="evidence fault"):
                commit_plan(
                    conn=conn, plan=plan, embeddings=vectors, identity=identity, log=_noop_log
                )
            assert not conn.in_transaction
            assert before == {
                table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in before
            }
            conn.execute("DROP TRIGGER fail_evidence")
            delete_path(conn=conn, watch_root=str(root), path_str="donor.md")
            assert read("donor.md") is None
            assert read("a/dest.md") == snapshots[1] and read("b/dest.md") == snapshots[2]
            assert conn.execute("SELECT count(*) FROM chunk_embedding_inputs").fetchone()[0] == 6
            assert (
                len(
                    conn.execute(
                        "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH 'shared'"
                    ).fetchall()
                )
                == 4
            )

            with pytest.raises(PalaceIndexError, match="requires plan_one"):
                index_one(
                    conn=conn,
                    embedder=FakeEmbedder(),
                    identity=identity,
                    file_kind="markdown",
                    change_kind="created",
                    path=root / "a/dest.md",
                    watch_root=root,
                    store=store,
                    log=_noop_log,
                )
            with pytest.raises(PalaceIndexError, match="requires plan_one"):
                build(store=store, full=True, embedder=FakeEmbedder())
        finally:
            conn.close()


def _assert_snapshot_budget_admission(store: Path, root: Path) -> None:
    from dataclasses import FrozenInstanceError, fields, replace
    from unittest.mock import patch

    from palace.index import (
        EmbeddingIdentity,
        EmbeddingRepresentation,
        FileVectorLimits,
        read_file_vectors,
        with_embedding_inputs,
        writer_lock,
    )
    from palace.index.embedder_config import EmbedderConfig, save_embedder_config
    from palace.index.schema import ChunkRecord, FileRecord

    representation = EmbeddingRepresentation("literal-v1", "fake-v1", "sections-v1", "heading-v1")
    save_embedder_config(
        store,
        EmbedderConfig("ollama", "qwen3-embedding:8b", EMBED_DIM, representation=representation),
    )
    identity = resolve_identity(store)
    tables = (
        "files",
        "chunks",
        "chunks_vec",
        "chunks_fts",
        "chunks_fts_rows",
        "chunk_embedding_inputs",
        "index_meta",
        "jsonl_cursors",
    )
    with writer_lock(store, operation="synthetic snapshot budget", timeout=0):
        conn = _open(store)
        try:

            def state() -> dict[str, Any]:
                return {
                    table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in tables
                }

            def read(name: str, limits: FileVectorLimits | None = None) -> Any:
                limits = limits or FileVectorLimits()
                return read_file_vectors(
                    conn=conn,
                    watch_root=root,
                    path=name,
                    expected_identity=identity,
                    max_bytes=limits.max_bytes,
                    max_chunks=limits.max_chunks,
                )

            def plan_file(name: str, first_body: str = "first body") -> FilePlan:
                note = root / name
                note.write_text(
                    '---\ntags: ["café", "雪"]\n---\n'
                    f"## Body\n{first_body}\n## More\nsecond body\n# Name\n"
                )
                ordinary = plan_one(
                    conn=conn,
                    path=note,
                    watch_root=root,
                    file_kind="markdown",
                    change_kind="created",
                    full=True,
                    log=_noop_log,
                )
                return with_embedding_inputs(
                    ordinary,
                    representation=representation,
                    inputs=[r.body for r in ordinary.rows],
                )

            def write(
                plan: FilePlan, limits: Any, *, selected: EmbeddingIdentity | None = identity
            ) -> None:
                with patch("palace.index.core._now_iso", return_value="2030-01-02T03:04:05+00:00"):
                    commit_plan(
                        conn=conn,
                        plan=plan,
                        embeddings=[[1.0] * identity.dim] * len(plan.rows),
                        identity=selected,
                        log=_noop_log,
                        snapshot_limits=limits,
                    )

            limits = FileVectorLimits()
            assert limits.max_bytes == 67108864 and limits.max_chunks == 16384
            with pytest.raises(FrozenInstanceError):
                # Deliberately violate the static type to prove runtime immutability.
                limits.max_bytes = 1  # type: ignore[misc]
            for field in ("max_bytes", "max_chunks"):
                for bad in (True, False, 0, -1, 1.5, "100", None):
                    # Deliberately bypass static input types to prove runtime refusal.
                    invalid_kwargs: dict[str, Any] = {field: bad}
                    with pytest.raises(PalaceIndexError, match="positive integers"):
                        FileVectorLimits(**invalid_kwargs)
                    with pytest.raises(PalaceIndexError, match="positive integers"):
                        read_file_vectors(
                            conn=conn,
                            watch_root=root,
                            path="absent.md",
                            expected_identity=identity,
                            **invalid_kwargs,
                        )
            with pytest.raises(PalaceIndexError, match="supported maximum"):
                FileVectorLimits(max_chunks=16385)
            assert read("absent.md", FileVectorLimits(max_bytes=10**100)) is None
            plan = plan_file("small.md")
            before = state()
            for bad_plan, selected in (
                (replace(plan, full_delete=False), identity),
                (replace(plan, noop=IndexOutcome(kind="markdown", noop=True)), identity),
                (replace(plan, kind="deleted", file_row=None), identity),
                (replace(plan, kind="jsonl", jsonl_offset=1), identity),
                (replace(plan, jsonl_offset=1), identity),
                (plan, None),
                (replace(plan, stored="../bad.md"), identity),
            ):
                statements: list[str] = []
                conn.set_trace_callback(statements.append)
                with pytest.raises(
                    PalaceIndexError, match="snapshot admission|normalized relative"
                ):
                    write(bad_plan, limits, selected=selected)
                conn.set_trace_callback(None)
                assert statements == [] and state() == before
            with pytest.raises(PalaceIndexError, match="must be FileVectorLimits"):
                write(plan, {})
            conn.execute("BEGIN")
            with pytest.raises(PalaceIndexError, match="idle connection"):
                write(plan, limits)
            assert conn.in_transaction
            conn.rollback()
            for budget in (FileVectorLimits(max_bytes=1), FileVectorLimits(max_chunks=1)):
                with pytest.raises(PalaceIndexError, match="bounds"):
                    write(plan, budget)
                assert not conn.in_transaction and state() == before
            assert read("small.md") is None
            write(plan, limits)
            snapshot = read("small.md")
            assert snapshot is not None and len(snapshot.chunks) == 3

            # Independent oracle: materialize a SMALL fixture and count its DB
            # scalar encodings in Python, not the production aggregate helper.
            def encoded(value: Any) -> int:
                if value is None:
                    return 0
                return len(value if isinstance(value, bytes) else str(value).encode("utf-8"))

            total = sum(
                encoded(value)
                for row in conn.execute(
                    "SELECT key,value FROM index_meta WHERE key IN "
                    "('embed_convention','embed_model','embed_provider','embed_dim')"
                )
                for value in row
            )
            total += encoded(
                conn.execute("SELECT sql FROM sqlite_master WHERE name='chunks_vec'").fetchone()[0]
            )
            for table, record in (("files", FileRecord), ("chunks", ChunkRecord)):
                columns = ",".join(f.name for f in fields(record))
                total += sum(
                    encoded(value)
                    for row in conn.execute(f"SELECT {columns} FROM {table}")
                    for value in row
                )
            total += sum(
                encoded(row[0]) for row in conn.execute("SELECT embedding FROM chunks_vec")
            )
            total += sum(
                encoded(row[0])
                for row in conn.execute("SELECT input_sha256 FROM chunk_embedding_inputs")
            )
            exact = FileVectorLimits(max_bytes=total, max_chunks=3)
            assert read("small.md", exact) == snapshot
            statements = []
            conn.set_trace_callback(statements.append)
            with pytest.raises(PalaceIndexError, match="bounds"):
                read("small.md", replace(exact, max_bytes=total - 1))
            conn.set_trace_callback(None)
            assert not any(
                sql.startswith("SELECT embedding FROM") or sql.startswith("SELECT chunk_id,")
                for sql in statements
            )
            before = state()
            replacement = plan_file("small.md", "a genuinely different replacement body")
            assert replacement.rows[0].chunk_id != plan.rows[0].chunk_id
            assert replacement.embed_inputs != plan.embed_inputs
            with pytest.raises(PalaceIndexError, match="bounds"):
                write(replacement, replace(exact, max_bytes=total - 1))
            assert state() == before and not conn.in_transaction
            assert read("small.md", exact) == snapshot
            write(plan, exact)
            assert read("small.md", exact) == snapshot

            # A pending FTS-map repair is included in rollback, not published
            # before snapshot capacity admission.
            conn.execute("DELETE FROM chunks_fts_rows")
            conn.execute("DELETE FROM index_meta WHERE key='fts_rowid_map'")
            before = state()
            with pytest.raises(PalaceIndexError, match="bounds"):
                write(plan, FileVectorLimits(max_bytes=1))
            assert state() == before and not conn.in_transaction
            write(plan, exact)
            assert read("small.md", exact) == snapshot

            verify_fts_rowid_map(conn)
            assert conn.execute(
                "SELECT value FROM index_meta WHERE key='fts_rowid_map'"
            ).fetchone() == ("complete",)
            assert conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 3

            # A post-commit read failure is a committed state, not a rollback.
            conn.execute("UPDATE chunk_embedding_inputs SET input_sha256='bad'")
            with pytest.raises(PalaceIndexError, match="input digest"):
                read("small.md", exact)
            assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 1
            write(plan, exact)
        finally:
            conn.close()

    # Ordinary breadcrumb plans can opt in too; no identity or model-input change.
    default_store, default_root = _isolated(store, root, "default-budget")
    with writer_lock(default_store, operation="synthetic default snapshot", timeout=0):
        conn = _open(default_store)
        try:
            note = default_root / "note.md"
            note.write_text("## Body\nunchanged breadcrumb input\n")
            plan = plan_one(
                conn=conn,
                path=note,
                watch_root=default_root,
                file_kind="markdown",
                change_kind="created",
                full=True,
                log=_noop_log,
            )
            default_identity = resolve_identity(default_store)
            commit_plan(
                conn=conn,
                plan=plan,
                embeddings=FakeEmbedder().embed(plan.embed_inputs),
                identity=default_identity,
                log=_noop_log,
                snapshot_limits=FileVectorLimits(),
            )
            assert (
                read_file_vectors(
                    conn=conn,
                    watch_root=default_root,
                    path="note.md",
                    expected_identity=default_identity,
                )
                is not None
            )
        finally:
            conn.close()


def _assert_expanded_snapshot_budget(store: Path, root: Path) -> None:
    from palace.index import FileVectorLimits, read_file_vectors, writer_lock

    # One generic expanded document, real parser/4096-wide DB/commit/readback.
    # Most boundaries use the small fixture above; no provider is invoked here.
    note = root / "expanded.md"
    note.write_text("\n\n".join(f"## Section {i}\n" + "expanded text " * 140 for i in range(3650)))
    with writer_lock(store, operation="synthetic expanded snapshot", timeout=0):
        conn = _open(store)
        try:
            identity = resolve_identity(store)
            assert identity.dim == 4096
            plan = plan_one(
                conn=conn,
                path=note,
                watch_root=root,
                file_kind="markdown",
                change_kind="created",
                full=True,
                log=_noop_log,
            )
            assert len(plan.rows) == 3650
            lower_bound = sum(
                4 * identity.dim + len(row.body.encode()) + len(row.body_hash) for row in plan.rows
            )
            assert lower_bound > FileVectorLimits().max_bytes
            vector = [1.0] + [0.0] * (identity.dim - 1)
            with pytest.raises(PalaceIndexError, match="bounds"):
                commit_plan(
                    conn=conn,
                    plan=plan,
                    embeddings=[vector] * len(plan.rows),
                    identity=identity,
                    log=_noop_log,
                    snapshot_limits=FileVectorLimits(),
                )
            assert (
                not conn.in_transaction
                and conn.execute("SELECT count(*) FROM files").fetchone()[0] == 0
            )
            limits = FileVectorLimits(max_bytes=80 * 1024 * 1024)
            commit_plan(
                conn=conn,
                plan=plan,
                embeddings=[vector] * len(plan.rows),
                identity=identity,
                log=_noop_log,
                snapshot_limits=limits,
            )
            with pytest.raises(PalaceIndexError, match="bounds"):
                read_file_vectors(
                    conn=conn, watch_root=root, path=note.name, expected_identity=identity
                )
            snapshot = read_file_vectors(
                conn=conn,
                watch_root=root,
                path=note.name,
                expected_identity=identity,
                max_bytes=limits.max_bytes,
                max_chunks=limits.max_chunks,
            )
            assert snapshot is not None and len(snapshot.chunks) == len(plan.rows)
            assert all(row.vector == tuple(vector) for row in snapshot.chunks)
            assert tuple(row.chunk.chunk_id for row in snapshot.chunks) == plan.chunk_ids
        finally:
            conn.close()


def test_plan_shapes_align_and_commit_rejects_vector_count_mismatch(
    tmp_store: Path, tmp_watch_root: Path
) -> None:
    _assert_supplied_inputs_and_snapshots(*_isolated(tmp_store, tmp_watch_root, "supplied"))
    _assert_snapshot_budget_admission(*_isolated(tmp_store, tmp_watch_root, "budget"))
    _assert_expanded_snapshot_budget(*_isolated(tmp_store, tmp_watch_root, "expanded"))
    note = tmp_watch_root / "plan.md"
    note.write_text("## A\nalpha\n## B\nbeta\n", encoding="utf-8")
    conn = _open(tmp_store)
    try:
        plan = plan_one(
            conn=conn,
            file_kind="markdown",
            change_kind="created",
            path=note,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        assert isinstance(plan, FilePlan)
        assert len(plan.embed_inputs) == len(plan.rows) == len(plan.chunk_ids) == 2
        with pytest.raises(PalaceIndexError, match="1 vectors for 2 planned rows"):
            commit_plan(
                conn=conn,
                plan=plan,
                embeddings=[[0.0] * EMBED_DIM],
                identity=resolve_identity(tmp_store),
                log=_noop_log,
            )
    finally:
        conn.close()


def test_full_plan_bypasses_hash_short_circuit_and_resets_jsonl_cursor(
    tmp_store: Path, tmp_watch_root: Path
) -> None:
    note = tmp_watch_root / "note.md"
    note.write_text("## A\nalpha\n", encoding="utf-8")
    events = tmp_watch_root / "events.jsonl"
    events.write_text('{"id":"synthetic-record","body":"one"}\n', encoding="utf-8")
    conn = _open(tmp_store)
    try:
        _index_markdown(
            conn=conn, embedder=FakeEmbedder(), path=note, watch_root=tmp_watch_root, log=_noop_log
        )
        _index_jsonl(
            conn=conn,
            embedder=FakeEmbedder(),
            path=events,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        from palace.index import EmbeddingRepresentation, read_file_vectors, with_embedding_inputs

        snapshot = read_file_vectors(
            conn=conn,
            watch_root=tmp_watch_root,
            path="events.jsonl",
            expected_identity=resolve_identity(tmp_store),
        )
        assert snapshot is not None and len(snapshot.chunks) == 1
        events.write_text(
            '{"id":"synthetic-record","body":"one"}\n{"body":"two"}\n', encoding="utf-8"
        )
        markdown_plan = plan_one(
            conn=conn,
            file_kind="markdown",
            change_kind="created",
            path=note,
            watch_root=tmp_watch_root,
            full=True,
            log=_noop_log,
        )
        jsonl_plan = plan_one(
            conn=conn,
            file_kind="jsonl",
            change_kind="created",
            path=events,
            watch_root=tmp_watch_root,
            full=True,
            log=_noop_log,
        )
        assert markdown_plan.full_delete is True
        assert len(markdown_plan.embed_inputs) == 1
        assert jsonl_plan.full_delete is True
        assert len(jsonl_plan.embed_inputs) == 2
        assert jsonl_plan.jsonl_offset == events.stat().st_size
        with pytest.raises(PalaceIndexError, match="markdown, code and text"):
            with_embedding_inputs(
                jsonl_plan,
                representation=EmbeddingRepresentation("x", "x", "x", "x"),
                inputs=jsonl_plan.embed_inputs,
            )
        assert (
            read_file_vectors(
                conn=conn,
                watch_root=tmp_watch_root,
                path="events.jsonl",
                expected_identity=resolve_identity(tmp_store),
            )
            == snapshot
        )
    finally:
        conn.close()


def test_statement_delete_and_transactional_delete_drop_the_same_rows(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    note = root / "a.md"
    note.write_text("## A\nalpha\n", encoding="utf-8")
    snapshots: list[tuple[int, int, int]] = []
    for index in range(2):
        store = tmp_path / f"store-{index}"
        store.mkdir()
        conn = _open(store)
        try:
            _index_markdown(
                conn=conn, embedder=FakeEmbedder(), path=note, watch_root=root, log=_noop_log
            )
            if index == 0:
                delete_path(conn=conn, watch_root=str(root), path_str="a.md")
            else:
                conn.execute("BEGIN")
                assert _delete_rows(conn=conn, watch_root=str(root), path_str="a.md") == 1
                conn.execute("COMMIT")
            snapshots.append(
                (
                    int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]),
                    int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]),
                    int(conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]),
                )
            )
        finally:
            conn.close()
    assert snapshots == [(0, 0, 0), (0, 0, 0)]

    # A replacement must not rescan the corpus once per stale chunk. Count
    # SQLite VM work rather than imposing a machine-dependent timing limit.
    store = tmp_path / "bulk-fts"
    store.mkdir()
    conn = _open(store)
    try:
        conn.execute("BEGIN")
        for index in range(5000):
            _insert_fts_chunk(conn, f"chunk-{index}", "synthetic searchable text")
        conn.execute("COMMIT")
        steps = 0

        def count_steps() -> int:
            nonlocal steps
            steps += 100
            return 0

        conn.execute("BEGIN")
        conn.set_progress_handler(count_steps, 100)
        _delete_fts_chunks(conn, [f"chunk-{index}" for index in range(1025)])
        conn.set_progress_handler(None, 0)
        assert steps < 1_000_000
        assert {r[0] for r in conn.execute("SELECT chunk_id FROM chunks_fts")} == {
            f"chunk-{index}" for index in range(1025, 5000)
        }
        verify_fts_rowid_map(conn)  # the lookup rows went with their keyword rows
        conn.execute("ROLLBACK")
        assert conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 5000
        verify_fts_rowid_map(conn)
    finally:
        conn.close()

    # Exercise failed commits as part of the same transaction-atomicity proof.
    # Each case owns its database so a failed rollback cannot contaminate another.
    for operation in ("index", "delete"):
        for failure_mode in ("automatic_rollback", "active", "rollback_failure"):
            case = tmp_path / f"{operation}-{failure_mode}"
            store, watch = case / "store", case / "watch"
            store.mkdir(parents=True)
            watch.mkdir()
            _assert_transaction_failure_preserves_primary_error(
                store, watch, operation, failure_mode
            )


def _publish_text(conn: sqlite3.Connection, key: str, text: str, value: float) -> FilePlan:
    plan = plan_text_source(watch_root=_store_of(conn) / "records", path=key, text=text)
    commit_plan(
        conn=conn,
        plan=plan,
        embeddings=[[value] * EMBED_DIM for _ in plan.rows],
        identity=resolve_identity(_store_of(conn)),
        log=_noop_log,
    )
    return plan


def test_logical_text_replacement_is_atomic_and_keyed(tmp_store: Path) -> None:
    from dataclasses import replace

    from palace.prepared import _collect_hit_evidence

    with closing(_open(tmp_store)) as db:
        identity = resolve_identity(tmp_store)
        with pytest.raises(PalaceIndexError, match="absolute"):
            plan_text_source(watch_root=Path("records"), path="items/a", text="unstable")
        for path, invalid in [
            ("a/../b", "hello"),
            ("a", "  "),
            ("a", "before\0after"),
            ("a", "\ud800"),
        ]:
            with pytest.raises(PalaceIndexError):
                plan_text_source(watch_root=tmp_store / "records", path=path, text=invalid)
        a = _publish_text(db, "items/a", "equal body", 1.0)
        b = _publish_text(db, "items/b", "equal body", 2.0)
        assert a.chunk_ids != b.chunk_ids
        long_text = "猫 and lantern\n" * 600
        change = plan_text_source(watch_root=tmp_store / "records", path="items/a", text=long_text)
        vectors = [[0.25] * EMBED_DIM for _ in change.rows]
        with pytest.raises(PalaceIndexError, match="planned rows"):
            commit_plan(
                conn=db, plan=change, embeddings=vectors[:-1], identity=identity, log=_noop_log
            )
        with pytest.raises(PalaceIndexError):
            commit_plan(
                conn=db,
                plan=change,
                embeddings=vectors,
                identity=replace(identity, dim=EMBED_DIM + 1),
                log=_noop_log,
            )
        db.execute(
            "CREATE TEMP TRIGGER reject_second BEFORE INSERT ON chunks "
            "WHEN new.window_index=1 BEGIN SELECT RAISE(ABORT,'second part'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="second part"):
            commit_plan(conn=db, plan=change, embeddings=vectors, identity=identity, log=_noop_log)
        assert set(db.execute("SELECT chunk_id FROM chunks")) == {
            (a.chunk_ids[0],),
            (b.chunk_ids[0],),
        }
        db.execute("DROP TRIGGER reject_second")
        commit_plan(conn=db, plan=change, embeddings=vectors, identity=identity, log=_noop_log)
    with closing(_open(tmp_store)) as db:
        evidence = _collect_hit_evidence(
            db,
            store=tmp_store,
            identity=identity,
            remote=False,
            chunk_ids=(*change.chunk_ids, *b.chunk_ids, *a.chunk_ids),
        )
        assert evidence[a.chunk_ids[0]].status == "missing-local-row"
        assert evidence[b.chunk_ids[0]].body == "equal body"
        assert len(change.rows) > 1 and all(
            evidence[row.chunk_id].body == row.body and evidence[row.chunk_id].window_index == i
            for i, row in enumerate(change.rows)
        )
        delete_path(conn=db, watch_root=str(tmp_store / "records"), path_str="items/a")
        assert db.execute("SELECT path,body FROM chunks").fetchall() == [("items/b", "equal body")]


def test_compaction_retries_busy_wal_and_preserves_feed_integrity(tmp_store: Path) -> None:
    from palace.index.vector_feed import (
        VectorFeedDiverged,
        enable_vector_feed,
        read_vector_feed_state,
    )

    path = prepare_chunks_db_path(tmp_store)
    token = "withdrawncedarquartz"
    raw = sqlite_vec.serialize_float32([0.375] * 16)
    with closing(_open(tmp_store)) as db:
        db.execute("PRAGMA busy_timeout=0")
        prior = enable_vector_feed(db)
        _publish_text(db, "items/a", token, 0.375)
        keep = _publish_text(db, "items/b", "currentcobalt", 0.625)
        with closing(sqlite3.connect(path, isolation_level=None)) as reader:
            reader.execute("BEGIN")
            assert reader.execute("SELECT body FROM chunks WHERE path='items/a'").fetchone() == (
                token,
            )
            _publish_text(db, "items/a", "currentamber", 0.875)
            with pytest.raises(PalaceIndexError, match="blocked"):
                compact_index(conn=db)
            assert reader.execute("SELECT body FROM chunks WHERE path='items/a'").fetchone() == (
                token,
            )
        compact_index(conn=db)
        state = read_vector_feed_state(db)
        assert state is not None and state.epoch != prior.epoch and state.feed_entries == 0
        assert db.execute("SELECT count(*) FROM chunks_vec_feed").fetchone() == (0,)
    for candidate in path.parent.glob(path.name + "*"):
        data = candidate.read_bytes()
        assert token.encode() not in data and raw not in data
    with closing(_open(tmp_store)) as db:
        assert db.execute(
            "SELECT embedding FROM chunks_vec WHERE chunk_id=?", keep.chunk_ids
        ).fetchone() == (sqlite_vec.serialize_float32([0.625] * EMBED_DIM),)
        assert db.execute(
            "SELECT body FROM chunks_fts WHERE chunks_fts MATCH 'currentamber OR currentcobalt' "
            "ORDER BY body"
        ).fetchall() == [("currentamber",), ("currentcobalt",)]
        db.execute("UPDATE chunks_vec_info SET value='unqualified' WHERE key='CREATE_VERSION'")
        with pytest.raises(PalaceIndexError, match="qualified sqlite-vec"):
            compact_index(conn=db)
        db.execute("UPDATE chunks_vec_info SET value=vec_version() WHERE key='CREATE_VERSION'")
        db.execute("UPDATE chunks_vec_feed_state SET chunk_inserts=chunk_inserts+1")
        with pytest.raises(VectorFeedDiverged):
            compact_index(conn=db)


def test_compaction_reclaims_non_wal_without_switching_journal(tmp_store: Path) -> None:
    path = prepare_chunks_db_path(tmp_store)
    token = "erasedquartzterm"
    with closing(_open(tmp_store)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA secure_delete=OFF")
        _publish_text(db, "items/a", token, 0.375)
        _publish_text(db, "items/b", "persistent", 0.625)
        assert token.encode() in path.read_bytes()
        delete_path(conn=db, watch_root=str(tmp_store / "records"), path_str="items/a")
        db.execute("BEGIN")
        with pytest.raises(PalaceIndexError, match="idle"):
            compact_index(conn=db)
        db.execute("ROLLBACK")
        compact_index(conn=db)
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert db.execute("SELECT path,body FROM chunks").fetchall() == [("items/b", "persistent")]
    data = path.read_bytes()
    assert token.encode() not in data and sqlite_vec.serialize_float32([0.375] * 16) not in data
    assert not Path(str(path) + "-journal").exists()


def test_package_exports_match_core_surface() -> None:
    import palace.index as index_package

    for removed in ("index_markdown", "index_jsonl", "index_code", "index_text"):
        assert removed not in index_package.__all__
        assert not hasattr(index_package, removed)
    for added in ("FilePlan", "plan_one", "commit_plan"):
        assert added in index_package.__all__
        assert getattr(index_package, added) is not None
    for name in index_package.__all__:
        assert getattr(index_package, name) is not None


@pytest.fixture(autouse=True)
def _isolate_store_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these tests off the operator's real store."""
    monkeypatch.delenv("PALACE_STORE", raising=False)
    return None


def _assert_transaction_failure_preserves_primary_error(
    tmp_store: Path, tmp_watch_root: Path, operation: str, failure_mode: str
) -> None:
    primary = sqlite3.OperationalError("database or disk is full")

    class FailingConnection(sqlite3.Connection):
        armed = False
        rollback_calls = 0

        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if self.armed and sql == "COMMIT":
                if failure_mode == "automatic_rollback":
                    super().execute("ROLLBACK")
                raise primary
            if self.armed and sql == "ROLLBACK":
                self.rollback_calls += 1
                if failure_mode == "rollback_failure":
                    raise sqlite3.OperationalError("rollback I/O failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        str(prepare_chunks_db_path(tmp_store)), isolation_level=None, factory=FailingConnection
    )
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        init_db(conn, store=tmp_store)
        note = tmp_watch_root / "failure.md"
        note.write_text("## A\noriginal\n", encoding="utf-8")
        original_plan = plan_one(
            conn=conn,
            file_kind="markdown",
            change_kind="created",
            path=note,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        commit_plan(
            conn=conn,
            plan=original_plan,
            embeddings=[[0.0] * EMBED_DIM],
            identity=resolve_identity(tmp_store),
            log=_noop_log,
        )
        original_hash = conn.execute("SELECT file_hash FROM files").fetchone()[0]
        note.write_text("## A\nreplacement\n", encoding="utf-8")
        plan = plan_one(
            conn=conn,
            file_kind="markdown",
            change_kind="modified",
            path=note,
            watch_root=tmp_watch_root,
            log=_noop_log,
        )
        conn.armed = True
        with pytest.raises(sqlite3.OperationalError) as caught:
            if operation == "index":
                commit_plan(
                    conn=conn,
                    plan=plan,
                    embeddings=[[1.0] * EMBED_DIM],
                    identity=resolve_identity(tmp_store),
                    log=_noop_log,
                )
            else:
                delete_path(conn=conn, watch_root=str(tmp_watch_root), path_str="failure.md")
        assert caught.value is primary
        assert conn.rollback_calls == (0 if failure_mode == "automatic_rollback" else 1)
        assert conn.in_transaction == (failure_mode == "rollback_failure")
        if failure_mode == "rollback_failure":
            assert primary.__notes__ == ["Rollback failed: rollback I/O failure"]
            conn.armed = False
            conn.execute("ROLLBACK")
        assert conn.execute("SELECT file_hash FROM files").fetchone()[0] == original_hash
        assert conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
