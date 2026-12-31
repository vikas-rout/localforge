"""Code outlines: tree-sitter when a grammar is already on disk, otherwise a built-in regex parser."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple


class Symbol(NamedTuple):
    line: int
    depth: int
    text: str


LANGUAGES = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".cs": "csharp", ".gd": "gdscript", ".rs": "rust", ".go": "go",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".h": "cpp", ".c": "cpp",
}  # fmt: skip

SKIP_DIRS = {
    "node_modules", "__pycache__", "venv", "env", "build", "dist", "target", "out", "bin", "obj",
    "vendor", "site-packages", "coverage",
}  # fmt: skip
MAX_FILE_BYTES = 2_000_000
_MAX_TEXT = 140

_NODES = {
    "python": {"class_definition", "function_definition"},
    "javascript": {"class_declaration", "function_declaration", "generator_function_declaration",
                   "method_definition"},
    "csharp": {"class_declaration", "struct_declaration", "interface_declaration", "enum_declaration",
               "record_declaration", "method_declaration", "constructor_declaration", "namespace_declaration"},
    "gdscript": {"class_definition", "function_definition", "constructor_definition", "class_name_statement",
                 "signal_statement", "enum_definition"},
    "rust": {"function_item", "function_signature_item", "struct_item", "enum_item", "trait_item", "impl_item",
             "mod_item", "macro_definition", "type_item"},
    "go": {"function_declaration", "method_declaration", "type_spec"},
    "cpp": {"function_definition", "class_specifier", "struct_specifier", "enum_specifier",
            "namespace_definition"},
}  # fmt: skip
_NODES["typescript"] = _NODES["tsx"] = _NODES["javascript"] | {
    "interface_declaration", "type_alias_declaration", "enum_declaration", "abstract_class_declaration",
    "internal_module",
}  # fmt: skip

_JS = [
    r"(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\b",
    r"(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\b",
    r"(?:export\s+)?(?:const|let|var)\s+[\w$]+\s*(?::[^=]+)?=\s*(?:async\s*)?"
    r"(?:function\b|(?:<[^>]*>\s*)?\([^)]*\)\s*(?::\s*[^=]+)?=>|[\w$]+\s*=>)",
    r"(?:(?:public|private|protected|static|override|readonly|async|get|set)\s+)*[#\w$]+\s*(?:<[^>]*>)?"
    r"\([^;]*\)\s*(?::\s*[^{;]+)?\{",
]
_TS = [*_JS, r"(?:export\s+)?(?:declare\s+)?(?:const\s+)?(?:interface|enum|namespace)\s+\w",
       r"(?:export\s+)?(?:declare\s+)?type\s+\w+[^=]*="]  # fmt: skip
_PATTERNS = {
    "python": [r"(?:async\s+)?def\s+\w", r"class\s+\w"],
    "javascript": _JS,
    "typescript": _TS,
    "tsx": _TS,
    "csharp": [
        r"(?:(?:public|private|protected|internal|static|abstract|sealed|partial|readonly|file)\s+)*"
        r"(?:class|struct|interface|enum|record|namespace)\s+\w",
        r"(?:(?:public|private|protected|internal|static|virtual|override|abstract|async|sealed|extern|"
        r"unsafe|new|partial)\s+)+(?:[\w<>\[\],.?]+\s+)*\w+\s*(?:<[^>]*>)?\s*\(",
    ],
    "gdscript": [r"(?:static\s+)?func\s+\w", r"class(?:_name)?\s+\w", r"signal\s+\w", r"enum\b"],
    "rust": [
        r"(?:pub(?:\([^)]*\))?\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
        r"(?:extern\s+(?:\"[^\"]*\"\s+)?)?fn\s+\w",
        r"(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?(?:struct|enum|trait|mod|union|type)\s+\w",
        r"(?:unsafe\s+)?impl\b",
        r"macro_rules!\s*\w",
    ],
    "go": [r"func\b", r"type\s+\w"],
    "cpp": [
        r"(?:template\s*<.*>\s*)?(?:typedef\s+)?(?:class|struct|union|enum(?:\s+class)?|namespace)\b[^;]*$",
        r"(?:template\s*<.*>\s*)?(?:[\w:<>,*&~\[\]]+\s+)*[*&]*[\w:~]+(?:operator\s*\S+)?\s*\([^;]*$",
    ],
}
_REGEX = {lang: re.compile("|".join(f"(?:{p})" for p in ps)) for lang, ps in _PATTERNS.items()}
_NOT_SYMBOLS = re.compile(
    r"(?:\}\s*)?(?:if|else|for|foreach|while|switch|catch|return|do|try|using|lock|new|throw|await|yield|case|"
    r"delete|sizeof|with|super|this|typeof|constructor\.)\b(?!\s*=)"
)
_C_NOISE = r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\""
_NOISE = {
    "python": re.compile(
        r"\"\"\".*?\"\"\"|'''.*?'''|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|#[^\n]*", re.DOTALL
    ),
    # A Rust lifetime ('a) is not a character literal, so only closed literals count there.
    "rust": re.compile(_C_NOISE + r"|'(?:\\.[^']*|[^'\\\n])'", re.DOTALL),
    "default": re.compile(_C_NOISE + r"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`", re.DOTALL),
}
_NOISE["gdscript"] = _NOISE["python"]


def _blank(match: re.Match[str]) -> str:
    text = match.group()
    if text[0] in "\"'`" and "\n" not in text:
        return text[0] + " " * (len(text) - 2) + text[-1]
    return re.sub(r"[^\n]", " ", text)


def _signature(line: str) -> str:
    text = re.sub(r"\s+", " ", line).strip()
    text = re.sub(r"\s*(?:\{\s*\}?|:)$", "", text)
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 3] + "..."


def regex_outline(source: str, language: str) -> list[Symbol]:
    noise = _NOISE.get(language, _NOISE["default"])
    masked = noise.sub(_blank, source).split("\n")
    pattern = _REGEX[language]
    symbols: list[Symbol] = []
    indents: list[int] = []
    for number, (code, original) in enumerate(zip(masked, source.split("\n"), strict=True), 1):
        text = code.expandtabs(4)
        stripped = text.strip()
        if not stripped or _NOT_SYMBOLS.match(stripped) or not pattern.match(stripped):
            continue
        indent = len(text) - len(text.lstrip())
        while indents and indents[-1] >= indent:
            indents.pop()
        symbols.append(Symbol(number, len(indents), _signature(original)))
        indents.append(indent)
    return symbols


@lru_cache(maxsize=1)
def _grammar_pack() -> Any:
    """The language pack, or None if it cannot be used (for example inside a small bundle)."""
    try:
        import tree_sitter_language_pack as pack

        if hasattr(pack, "pack_with_config"):
            return pack.pack_with_config(pack.PackConfig())
        return pack
    except Exception:
        return None


@lru_cache(maxsize=32)
def _load_parser(language: str) -> Any:
    """A tree-sitter parser, or None. Never goes online unless LOCALFORGE_FETCH_GRAMMARS=1."""
    try:
        from tree_sitter import Parser

        pack = _grammar_pack()
        if hasattr(pack, "language_cache_only"):
            if os.environ.get("LOCALFORGE_FETCH_GRAMMARS") == "1" and language not in pack.downloaded_languages():
                pack.download([language])
            return Parser(pack.language_cache_only(language))
        return Parser(pack.get_language(language))  # releases that ship the grammars in the wheel
    except Exception:
        return None


def tree_sitter_outline(source: str, language: str) -> list[Symbol] | None:
    parser = _load_parser(language)
    if parser is None:
        return None
    try:
        root = parser.parse(source.encode("utf-8")).root_node
        lines = source.split("\n")
        wanted = _NODES[language]
        symbols: list[Symbol] = []
        stack = [(root, 0)]
        while stack:
            node, depth = stack.pop()
            is_symbol = node.type in wanted
            if node.type == "variable_declarator":  # const handler = () => {...}
                value = node.child_by_field_name("value")
                is_symbol = value is not None and value.type in ("arrow_function", "function_expression")
            if node.type in ("class_specifier", "struct_specifier", "enum_specifier"):
                is_symbol = node.child_by_field_name("body") is not None
            if is_symbol:
                row = node.start_point[0]
                name = node.child_by_field_name("name")
                if name is not None and "@" in lines[row][:40]:  # skip decorators and attributes
                    row = name.start_point[0]
                symbols.append(Symbol(row + 1, depth, _signature(lines[row])))
            stack += [(child, depth + is_symbol) for child in reversed(node.children)]
        return symbols
    except Exception:
        return None


def outline(source: str, language: str) -> list[Symbol]:
    source = source.replace("\r\n", "\n")
    symbols = tree_sitter_outline(source, language)
    return regex_outline(source, language) if symbols is None else symbols


def _source_files(root: Path) -> Iterator[Path]:
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if Path(name).suffix.lower() in LANGUAGES:
                yield Path(folder, name)


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def ast_map(target: Path, root: Path, max_lines: int = 120) -> str:
    """Outline of one file, or of every source file below a folder, in at most ``max_lines`` lines."""
    max_lines = max(5, min(max_lines, 2000))
    if not target.exists():
        return f"error: not found: {target.name}"
    if target.is_file() and target.suffix.lower() not in LANGUAGES:
        return f"error: unsupported file type: {target.suffix or target.name}"
    out: list[str] = []
    files = [target] if target.is_file() else list(_source_files(target))
    for position, path in enumerate(files):
        source = _read(path)
        symbols = outline(source, LANGUAGES[path.suffix.lower()]) if source is not None else []
        label = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        note = " (skipped: too large or unreadable)" if source is None else ""
        out.append(f"{label}{note}")
        out += [f"{s.line:>5}: {'  ' * s.depth}{s.text}" for s in symbols]
        if len(out) > max_lines:
            hidden = len(files) - position - 1
            out = out[: max_lines - 1]
            out.append(f"... truncated ({hidden} more files); pass a narrower path or a larger max_lines")
            break
    return "\n".join(out) if out else "no supported source files found"
