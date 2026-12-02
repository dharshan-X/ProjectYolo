import ast
import hashlib
import json
import math
import os
import re
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

"""
Local Codebase RAG & Continuously Updated Semantic Index.
Maintains an incremental AST + BM25/TF-IDF semantic index that updates automatically
on file changes and optionally synchronizes with a local Qdrant vector database when
OpenAI embeddings are configured.
"""

RAG_DB_PATH = YOLO_HOME / "memory" / "codebase_rag"
SEMANTIC_INDEX_DIR = YOLO_HOME / "memory" / "semantic_index"
COLLECTION_NAME = "codebase"

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".next",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
}
IGNORED_EXTS = {
    ".pyc",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".mp4",
    ".sqlite",
    ".db",
    ".so",
    ".dll",
    ".dylib",
}
MAX_FILE_SIZE = 500 * 1024  # 500 KB limit for text files

_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "what", "all", "can", "when", "where",
    "how", "who", "which", "into", "out", "use", "using", "used", "def", "class",
    "return", "import", "true", "false", "none", "null", "self", "var", "let", "const",
}


def _chunk_text(text: str, chunk_size: int = 1500, overlap: int = 200) -> List[str]:
    """Split text into overlapping chunks based on characters (simple approximation)."""
    if not text:
        return []
    if chunk_size <= 0:
        chunk_size = 1500
    step = max(1, chunk_size - overlap)
    chunks = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        start += step
    return chunks


def _chunk_text_with_lines(text: str, chunk_size: int = 1500, overlap: int = 200) -> List[dict]:
    """Split text into overlapping chunks while recording 1-based start and end line numbers."""
    raw_chunks = _chunk_text(text, chunk_size=chunk_size, overlap=overlap)
    if not raw_chunks:
        return []
    step = max(1, (chunk_size if chunk_size > 0 else 1500) - overlap)
    results = []
    for idx, chunk in enumerate(raw_chunks):
        start_char = idx * step
        end_char = min(len(text), start_char + len(chunk))
        start_line = text.count("\n", 0, start_char) + 1
        end_line = text.count("\n", 0, end_char) + 1
        results.append(
            {
                "chunk_index": idx,
                "start_line": start_line,
                "end_line": max(start_line, end_line),
                "content": chunk,
            }
        )
    return results


def _tokenize_code_text(text: str) -> List[str]:
    """Tokenize code and prose into normalized identifier and sub-identifier tokens."""
    if not text:
        return []
    raw_words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+", text)
    tokens: List[str] = []
    for word in raw_words:
        lower = word.lower().strip("_")
        if len(lower) < 2 or lower in _STOPWORDS:
            continue
        tokens.append(lower)
        # Split snake_case and camelCase into semantic sub-tokens
        parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", word).split("_")
        if len(parts) > 1:
            for part in parts:
                p_low = part.lower()
                if len(p_low) >= 2 and p_low not in _STOPWORDS:
                    tokens.append(p_low)
    return tokens


def _extract_file_semantic_headers(file_path: Path, content: str) -> Tuple[List[str], List[str]]:
    """Extract defined symbol names and docstrings/comments from a source file."""
    symbols: List[str] = []
    docstrings: List[str] = []
    suffix = file_path.suffix.lower()

    if suffix == ".py":
        try:
            tree = ast.parse(content, filename=str(file_path))
            mod_doc = ast.get_docstring(tree)
            if mod_doc:
                docstrings.append(mod_doc)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    symbols.append(node.name)
                    doc = ast.get_docstring(node)
                    if doc:
                        docstrings.append(doc)
                    # Blender bl_idname / bl_label attributes
                    if isinstance(node, ast.ClassDef):
                        for stmt in node.body:
                            if isinstance(stmt, ast.Assign):
                                for target in stmt.targets:
                                    if isinstance(target, ast.Name) and target.id in {"bl_idname", "bl_label"}:
                                        if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                                            symbols.append(stmt.value.value)
        except SyntaxError:
            pass
    else:
        for match in re.finditer(
            r"(?:function|class|interface|type|const|let|var|def|fn|func)\s+([A-Za-z_][A-Za-z0-9_]*)",
            content,
        ):
            symbols.append(match.group(1))
        for match in re.finditer(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{", content, flags=re.MULTILINE):
            symbols.append(match.group(1))

    return list(dict.fromkeys(symbols)), docstrings


def _is_indexable_file(path: Path, root: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() in IGNORED_EXTS:
        return False
    try:
        rel = path.relative_to(root)
        for part in rel.parts[:-1]:
            if part in IGNORED_DIRS or part.startswith("."):
                return False
        if path.name.startswith("."):
            return False
        if path.stat().st_size > MAX_FILE_SIZE:
            return False
    except Exception:
        return False
    return True


class ContinuousSemanticIndex:
    """Incremental workspace semantic index supporting instant file-level updates and hybrid search."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: Dict[str, dict] = {}
        self._dirty_files: Dict[str, set] = {}

    def _index_file_path(self, root: Path) -> Path:
        SEMANTIC_INDEX_DIR.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
        return SEMANTIC_INDEX_DIR / f"index_{digest}.json"

    def _load_workspace_index(self, root: Path) -> dict:
        key = str(root.resolve())
        if key in self._cache:
            return self._cache[key]
        idx_path = self._index_file_path(root)
        if idx_path.is_file():
            try:
                data = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "files" in data:
                    self._cache[key] = data
                    return data
            except Exception:
                pass
        data = {"workspace": key, "files": {}}
        self._cache[key] = data
        return data

    def _save_workspace_index(self, root: Path, data: dict) -> None:
        idx_path = self._index_file_path(root)
        try:
            idx_path.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            pass

    def _build_file_entry(self, path: Path, root: Path) -> Optional[dict]:
        try:
            stat = path.stat()
            content = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return None
        if not content.strip():
            return None

        sha = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()
        rel_path = str(path.relative_to(root))
        symbols, docstrings = _extract_file_semantic_headers(path, content)
        chunks_meta = _chunk_text_with_lines(content)
        indexed_chunks = []
        for ch in chunks_meta:
            token_counts: Dict[str, int] = {}
            for tok in _tokenize_code_text(f"{rel_path} {' '.join(symbols)} {ch['content']}"):
                token_counts[tok] = token_counts.get(tok, 0) + 1
            indexed_chunks.append(
                {
                    "chunk_index": ch["chunk_index"],
                    "start_line": ch["start_line"],
                    "end_line": ch["end_line"],
                    "content": ch["content"],
                    "tokens": token_counts,
                }
            )
        return {
            "sha256": sha,
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "symbols": symbols,
            "docstrings": docstrings[:10],
            "chunks": indexed_chunks,
        }

    def sync_workspace(self, root: Optional[Path] = None, force: bool = False) -> Tuple[int, int, int, int]:
        """Incrementally synchronize the semantic index with the filesystem.

        Returns (total_files, total_chunks, updated_files, removed_files).
        """
        workspace = (root or Path.cwd()).resolve()
        with self._lock:
            data = self._load_workspace_index(workspace)
            files_map: Dict[str, dict] = data.setdefault("files", {})
            if force:
                files_map.clear()

            seen_rel_paths = set()
            updated_files = 0

            for dirpath, dirnames, filenames in os.walk(workspace):
                dirnames[:] = [
                    d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")
                ]
                for fname in filenames:
                    if fname.startswith("."):
                        continue
                    fpath = Path(dirpath) / fname
                    if fpath.suffix.lower() in IGNORED_EXTS:
                        continue
                    try:
                        stat = fpath.stat()
                        if stat.st_size > MAX_FILE_SIZE:
                            continue
                        rel = str(fpath.relative_to(workspace))
                    except Exception:
                        continue

                    seen_rel_paths.add(rel)
                    existing = files_map.get(rel)
                    if (
                        not force
                        and existing
                        and existing.get("mtime_ns") == stat.st_mtime_ns
                        and existing.get("size") == stat.st_size
                    ):
                        continue

                    entry = self._build_file_entry(fpath, workspace)
                    if entry is not None:
                        if not existing or existing.get("sha256") != entry["sha256"] or force:
                            updated_files += 1
                        files_map[rel] = entry
                    elif rel in files_map:
                        del files_map[rel]

            removed_keys = [k for k in list(files_map.keys()) if k not in seen_rel_paths]
            for k in removed_keys:
                del files_map[k]

            if updated_files > 0 or removed_keys or force:
                self._save_workspace_index(workspace, data)

            total_files = len(files_map)
            total_chunks = sum(len(v.get("chunks", [])) for v in files_map.values())
            return total_files, total_chunks, updated_files, len(removed_keys)

    def notify_file_changed(self, path: Path | str, root: Optional[Path] = None) -> bool:
        """Immediately update a single modified/created file (or directory) in the semantic index."""
        workspace = (root or Path.cwd()).resolve()
        target = Path(path).expanduser().resolve()
        with self._lock:
            data = self._load_workspace_index(workspace)
            files_map: Dict[str, dict] = data.setdefault("files", {})
            if target.is_dir():
                self.sync_workspace(workspace, force=False)
                return True
            if not target.is_relative_to(workspace) or not _is_indexable_file(target, workspace):
                return False
            rel = str(target.relative_to(workspace))
            entry = self._build_file_entry(target, workspace)
            if entry is not None:
                files_map[rel] = entry
                self._save_workspace_index(workspace, data)
                return True
            return False

    def notify_file_deleted(self, path: Path | str, root: Optional[Path] = None) -> bool:
        """Immediately remove a deleted file or directory prefix from the semantic index."""
        workspace = (root or Path.cwd()).resolve()
        target = Path(path).expanduser().resolve()
        with self._lock:
            data = self._load_workspace_index(workspace)
            files_map: Dict[str, dict] = data.setdefault("files", {})
            if not target.is_relative_to(workspace):
                return False
            rel = str(target.relative_to(workspace))
            removed = False
            prefix = rel.rstrip("/") + "/"
            for key in list(files_map.keys()):
                if key == rel or key.startswith(prefix):
                    del files_map[key]
                    removed = True
            if removed:
                self._save_workspace_index(workspace, data)
            return removed

    def search(self, query: str, root: Optional[Path] = None, limit: int = 5) -> List[dict]:
        """Run hybrid BM25 + symbol/path/phrase semantic scoring over the incrementally synced workspace."""
        workspace = (root or Path.cwd()).resolve()
        with self._lock:
            self.sync_workspace(workspace, force=False)
            data = self._load_workspace_index(workspace)
            files_map: Dict[str, dict] = data.get("files", {})
            if not files_map:
                return []

            query_tokens = _tokenize_code_text(query)
            query_lower = query.strip().lower()
            if not query_tokens and not query_lower:
                return []

            all_chunks: List[Tuple[str, dict, dict]] = []
            doc_freq: Dict[str, int] = {}
            total_doc_len = 0

            for rel_path, fentry in files_map.items():
                for ch in fentry.get("chunks", []):
                    all_chunks.append((rel_path, fentry, ch))
                    tokens_dict: Dict[str, int] = ch.get("tokens", {})
                    doc_len = sum(tokens_dict.values()) or 1
                    total_doc_len += doc_len
                    for tok in set(query_tokens):
                        if tok in tokens_dict:
                            doc_freq[tok] = doc_freq.get(tok, 0) + 1

            num_docs = len(all_chunks)
            if num_docs == 0:
                return []
            avg_dl = max(1.0, total_doc_len / num_docs)
            k1 = 1.5
            b = 0.75

            scored_hits: List[dict] = []
            for rel_path, fentry, ch in all_chunks:
                tokens_dict = ch.get("tokens", {})
                doc_len = sum(tokens_dict.values()) or 1
                score = 0.0

                for tok in query_tokens:
                    tf = tokens_dict.get(tok, 0)
                    if tf > 0:
                        df = doc_freq.get(tok, 1)
                        idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
                        denom = tf + k1 * (1.0 - b + b * (doc_len / avg_dl))
                        score += idf * ((tf * (k1 + 1.0)) / denom)

                content_lower = ch.get("content", "").lower()
                rel_lower = rel_path.lower()
                file_symbols = [s.lower() for s in fentry.get("symbols", [])]

                # Exact phrase boost
                if len(query_lower) >= 3 and query_lower in content_lower:
                    score += 4.0

                # Symbol and file path match boosts
                for tok in set(query_tokens):
                    if any(tok == sym or tok in sym for sym in file_symbols):
                        score += 1.5
                    if tok in rel_lower:
                        score += 1.2

                if score > 0:
                    scored_hits.append(
                        {
                            "file": rel_path,
                            "chunk_index": ch.get("chunk_index", 0),
                            "start_line": ch.get("start_line", 1),
                            "end_line": ch.get("end_line", 1),
                            "content": ch.get("content", ""),
                            "symbols": fentry.get("symbols", []),
                            "score": score,
                        }
                    )

            scored_hits.sort(key=lambda item: item["score"], reverse=True)
            return scored_hits[: max(1, limit)]


SEMANTIC_INDEX = ContinuousSemanticIndex()


def notify_file_changed(path: Path | str, root: Optional[Path] = None) -> bool:
    """Hook called by file modification tools to keep the semantic index continuously updated."""
    try:
        return SEMANTIC_INDEX.notify_file_changed(path, root=root)
    except Exception:
        return False


def notify_file_deleted(path: Path | str, root: Optional[Path] = None) -> bool:
    """Hook called by file deletion/move tools to prune deleted entries from the semantic index."""
    try:
        return SEMANTIC_INDEX.notify_file_deleted(path, root=root)
    except Exception:
        return False


def _get_qdrant_client() -> QdrantClient:
    RAG_DB_PATH.mkdir(parents=True, exist_ok=True)
    import time

    max_retries = 5
    for i in range(max_retries):
        try:
            client = QdrantClient(path=str(RAG_DB_PATH))
            break
        except Exception as e:
            if "already accessed by another instance" in str(e) and i < max_retries - 1:
                time.sleep(1 + i)
                continue
            raise

    embed_dim = int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))
    try:
        client.get_collection(COLLECTION_NAME)
    except Exception:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=embed_dim, distance=Distance.COSINE),
        )
    return client


def _get_openai_client() -> OpenAI:
    from llm_router import load_llm_config

    llm_cfg = load_llm_config()
    api_key = os.getenv("OPENAI_API_KEY") or llm_cfg.api_key
    base_url = os.getenv("OPENAI_BASE_URL") or (
        llm_cfg.base_url
        if llm_cfg.provider in ["openai", "compatible", "openrouter"]
        else "https://api.openai.com/v1"
    )

    if not api_key:
        raise ValueError("OPENAI_API_KEY or LLM_API_KEY must be set for Codebase RAG embeddings.")
    return OpenAI(api_key=api_key, base_url=base_url)


def _get_embedding(text: str, client: OpenAI) -> List[float]:
    embedding_model = os.getenv("EMBEDDING_MODEL_NAME", "text-embedding-3-small")
    response = client.embeddings.create(model=embedding_model, input=text)
    return response.data[0].embedding


def _get_embeddings_batch(texts: List[str], client: OpenAI) -> List[List[float]]:
    if not texts:
        return []
    embedding_model = os.getenv("EMBEDDING_MODEL_NAME", "text-embedding-3-small")
    response = client.embeddings.create(model=embedding_model, input=texts)
    return [d.embedding for d in sorted(response.data, key=lambda x: x.index)]


@register_tool()
def codebase_index() -> str:
    """
    Synchronizes the continuously updated local semantic index (AST symbols + BM25 chunks)
    and, when OpenAI embeddings are configured, indexes vectors into the local Qdrant database.
    """
    try:
        cwd = Path.cwd().resolve()
        total_files, total_chunks, updated_files, removed_files = SEMANTIC_INDEX.sync_workspace(
            cwd, force=False
        )

        vector_status = "local semantic index synced"
        try:
            o_client = _get_openai_client()
            q_client = _get_qdrant_client()

            try:
                q_client.delete_collection(COLLECTION_NAME)
            except Exception:
                pass

            embed_dim = int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))
            q_client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=VectorParams(size=embed_dim, distance=Distance.COSINE),
            )

            points = []
            point_id = 1
            batch_texts: List[str] = []
            batch_metadata: List[dict] = []

            def _flush_batch() -> None:
                nonlocal point_id, points, batch_texts, batch_metadata
                if not batch_texts:
                    return
                embeddings = _get_embeddings_batch(batch_texts, o_client)
                for i, embedding in enumerate(embeddings):
                    points.append(
                        PointStruct(
                            id=point_id,
                            vector=embedding,
                            payload=batch_metadata[i],
                        )
                    )
                    point_id += 1
                    if len(points) >= 100:
                        q_client.upsert(collection_name=COLLECTION_NAME, points=points)
                        points.clear()
                batch_texts.clear()
                batch_metadata.clear()

            workspace_data = SEMANTIC_INDEX._load_workspace_index(cwd)
            for rel_path, fentry in workspace_data.get("files", {}).items():
                for ch in fentry.get("chunks", []):
                    chunk_text = ch.get("content", "")
                    text_to_embed = f"File: {rel_path}\n\n{chunk_text}"
                    batch_texts.append(text_to_embed)
                    batch_metadata.append(
                        {
                            "file": rel_path,
                            "chunk_index": ch.get("chunk_index", 0),
                            "start_line": ch.get("start_line", 1),
                            "end_line": ch.get("end_line", 1),
                            "content": chunk_text,
                        }
                    )
                    if len(batch_texts) >= 100:
                        _flush_batch()

            _flush_batch()
            if points:
                q_client.upsert(collection_name=COLLECTION_NAME, points=points)
            vector_status = "local semantic index + Qdrant vector DB synced"
        except Exception:
            # Offline or no OpenAI embedding key: local continuous semantic index is still ready
            pass

        result = (
            f"Codebase indexed successfully ({vector_status}). "
            f"Processed {total_files} files into {total_chunks} chunks "
            f"(updated={updated_files}, removed={removed_files})."
        )
        audit_log(
            "codebase_index",
            {
                "files": total_files,
                "chunks": total_chunks,
                "updated": updated_files,
                "removed": removed_files,
            },
            "success",
        )
        return result

    except Exception as e:
        audit_log("codebase_index", {}, "error", str(e))
        return f"Error indexing codebase: {e}"


@register_tool()
def codebase_search(query: str, limit: int = 5) -> str:
    """
    Search the codebase using the continuously updated semantic index (and Qdrant vectors when available).
    Automatically picks up newly created, edited, or deleted files before searching.
    """
    try:
        if not query or not query.strip():
            return "Error: Query cannot be empty."

        cwd = Path.cwd().resolve()
        local_hits = SEMANTIC_INDEX.search(query, root=cwd, limit=limit)

        vector_hits: List[dict] = []
        try:
            o_client = _get_openai_client()
            q_client = _get_qdrant_client()
            query_vector = _get_embedding(query, o_client)
            search_result = q_client.search(  # type: ignore
                collection_name=COLLECTION_NAME, query_vector=query_vector, limit=limit
            )
            for hit in search_result or []:
                payload = hit.payload or {}
                vector_hits.append(
                    {
                        "file": payload.get("file", "Unknown file"),
                        "chunk_index": payload.get("chunk_index", 0),
                        "start_line": payload.get("start_line", 1),
                        "end_line": payload.get("end_line", 1),
                        "content": payload.get("content", ""),
                        "score": float(hit.score),
                    }
                )
        except Exception:
            pass

        merged: Dict[Tuple[str, int], dict] = {}
        max_local = max((h["score"] for h in local_hits), default=1.0) or 1.0
        for hit in local_hits:
            key = (hit["file"], hit.get("chunk_index", 0))
            norm_score = hit["score"] / max_local
            merged[key] = {**hit, "score": norm_score}

        for vhit in vector_hits:
            key = (vhit["file"], vhit.get("chunk_index", 0))
            if key in merged:
                merged[key]["score"] = (merged[key]["score"] + vhit["score"]) / 2.0
            else:
                merged[key] = vhit

        final_hits = sorted(merged.values(), key=lambda item: item["score"], reverse=True)[: max(1, limit)]

        if not final_hits:
            audit_log("codebase_search", {"query": query, "hits": 0}, "success")
            return f"No relevant code found for query: '{query}'"

        output = [f"Semantic search results for: '{query}'\n" + "=" * 40]
        for hit in final_hits:
            file_path = hit.get("file", "Unknown file")
            start_line = hit.get("start_line", 1)
            end_line = hit.get("end_line", start_line)
            content = hit.get("content", "").strip()
            score = hit.get("score", 0.0)

            output.append(
                f"\n📂 File: {file_path}:{start_line}-{end_line} (Score: {score:.3f})"
            )
            output.append("-" * 40)
            output.append(content)
            output.append("-" * 40)

        audit_log("codebase_search", {"query": query, "hits": len(final_hits)}, "success")
        return "\n".join(output)

    except Exception as e:
        audit_log("codebase_search", {"query": query}, "error", str(e))
        return f"Error searching codebase: {e}"
