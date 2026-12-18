from __future__ import annotations

from pathlib import Path, PurePosixPath

import tree_sitter_python
from pydantic import BaseModel, ConfigDict
from tree_sitter import Language, Node, Parser

MAX_PYTHON_MAP_FILES = 100
MAX_PYTHON_FILE_BYTES = 128 * 1024
MAX_PYTHON_MAP_BYTES = 2 * 1024 * 1024
MAX_SYMBOLS_PER_FILE = 100
MAX_PLANNER_SYMBOL_CANDIDATES = 120
MAX_PLANNER_SYMBOL_PATH_BYTES = 10 * 1024

_PYTHON_LANGUAGE = Language(tree_sitter_python.language())


class PythonSymbol(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    name: str
    line: int
    end_line: int


class PythonFileMap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    symbols: list[PythonSymbol]
    has_syntax_errors: bool
    skipped_reason: str | None
    symbols_truncated: bool


class PythonRepositoryMap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    python_file_count: int
    scanned_file_count: int
    files: list[PythonFileMap]
    truncated: bool


class PlannerSymbolCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    kind: str
    name: str
    line: int
    end_line: int


def planner_symbol_candidates(
    repository_map: PythonRepositoryMap, candidate_paths: list[str]
) -> list[PlannerSymbolCandidate]:
    files_by_path = {file.path: file for file in repository_map.files}
    candidates: list[PlannerSymbolCandidate] = []
    path_bytes = 0
    for path in candidate_paths:
        file_map = files_by_path.get(path)
        if file_map is None:
            continue
        for symbol in file_map.symbols:
            candidate = PlannerSymbolCandidate(path=path, **symbol.model_dump())
            candidate_size = len(candidate.model_dump_json().encode("utf-8"))
            if len(candidates) >= MAX_PLANNER_SYMBOL_CANDIDATES:
                return candidates
            if path_bytes + candidate_size > MAX_PLANNER_SYMBOL_PATH_BYTES:
                return candidates
            candidates.append(candidate)
            path_bytes += candidate_size
    return candidates


def _name(node: Node, source: bytes) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return None
    return source[name_node.start_byte : name_node.end_byte].decode(
        "utf-8", errors="replace"
    )


def _contains_definition(node: Node) -> bool:
    if node.type in {"class_definition", "function_definition"}:
        return True
    return any(_contains_definition(child) for child in node.named_children)


def _collect_symbols(
    node: Node,
    source: bytes,
    symbols: list[PythonSymbol],
    class_name: str | None = None,
    inside_function: bool = False,
) -> bool:
    if len(symbols) >= MAX_SYMBOLS_PER_FILE:
        return _contains_definition(node)
    if node.type == "decorated_definition":
        for child in node.named_children:
            if child.type in {"function_definition", "class_definition"}:
                if _collect_symbols(
                    child, source, symbols, class_name, inside_function
                ):
                    return True
        return False
    if node.type == "class_definition":
        name = _name(node, source)
        qualified_name = f"{class_name}.{name}" if class_name and name else name
        if name is not None and not inside_function:
            symbols.append(
                PythonSymbol(
                    kind="class",
                    name=qualified_name or name,
                    line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                )
            )
        body = node.child_by_field_name("body")
        if body is not None and not inside_function:
            for child in body.named_children:
                if _collect_symbols(child, source, symbols, qualified_name, False):
                    return True
        return False
    if node.type == "function_definition":
        name = _name(node, source)
        if name is not None and not inside_function:
            symbols.append(
                PythonSymbol(
                    kind="method" if class_name else "function",
                    name=f"{class_name}.{name}" if class_name else name,
                    line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                )
            )
        return False
    for child in node.named_children:
        if _collect_symbols(child, source, symbols, class_name, inside_function):
            return True
    return False


def build_python_repository_map(
    workspace: Path, python_paths: list[str]
) -> PythonRepositoryMap:
    root = workspace.resolve(strict=True)
    parser = Parser(_PYTHON_LANGUAGE)
    files: list[PythonFileMap] = []
    total_bytes = 0
    truncated = len(python_paths) > MAX_PYTHON_MAP_FILES

    for relative_path in python_paths[:MAX_PYTHON_MAP_FILES]:
        path = PurePosixPath(relative_path)
        if path.is_absolute() or ".." in path.parts:
            continue
        candidate = root.joinpath(*path.parts)
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
            if not resolved.is_file():
                continue
            size = resolved.stat().st_size
        except (OSError, RuntimeError, ValueError):
            continue

        if size > MAX_PYTHON_FILE_BYTES:
            files.append(
                PythonFileMap(
                    path=relative_path,
                    symbols=[],
                    has_syntax_errors=False,
                    skipped_reason="file_size_limit",
                    symbols_truncated=False,
                )
            )
            continue
        if total_bytes + size > MAX_PYTHON_MAP_BYTES:
            truncated = True
            break

        try:
            source = resolved.read_bytes()
        except OSError:
            continue
        total_bytes += len(source)
        tree = parser.parse(source)
        symbols: list[PythonSymbol] = []
        symbols_truncated = _collect_symbols(tree.root_node, source, symbols)
        files.append(
            PythonFileMap(
                path=relative_path,
                symbols=symbols,
                has_syntax_errors=tree.root_node.has_error,
                skipped_reason=None,
                symbols_truncated=symbols_truncated,
            )
        )

    return PythonRepositoryMap(
        python_file_count=len(python_paths),
        scanned_file_count=sum(item.skipped_reason is None for item in files),
        files=files,
        truncated=truncated,
    )
