"""Innovation 1: accurate outlines and verified, atomic edits."""

import os

import pytest

from localforge import ast_tools, cli
from localforge.ast_tools import ast_map, regex_outline
from localforge.hashline import HashlineError, apply_edits, line_hash, read_window, undo_last

SOURCES = {
    "python": (
        '"""def not_code(): pass"""\nimport os\n\n\nclass A(Base):\n    @property\n    def name(self) -> str:\n'
        '        x = "class B:"\n        return x\n\n    async def run(self):\n        if (a):\n            pass\n\n\n'
        "def main():  # def nope\n    pass\n",
        ["class A(Base)", "def name(self) -> str", "async def run(self)", "def main(): # def nope"],
    ),
    "javascript": (
        "// class Nope {}\nexport default class App {\n  constructor(a) {\n    if (a) {\n    }\n  }\n"
        "  async load() {\n  }\n}\nexport const go = async (x) => {\n};\nfunction plain(a, b) {\n}\nplain(1, 2);\n",
        ["export default class App", "constructor(a)", "async load()", "export const go = async (x) =>",
         "function plain(a, b)"],
    ),
    "typescript": (
        "export interface User {\n  id: number;\n}\nexport type Id = string;\nenum Color { Red }\n"
        "export abstract class Repo<T> {\n  private async find(id: Id): Promise<T> {\n    return x;\n  }\n}\n",
        ["export interface User", "export type Id = string;", "enum Color { Red }", "export abstract class Repo<T>",
         "private async find(id: Id): Promise<T>"],
    ),
    "csharp": (
        "namespace Game\n{\n    public sealed class Player : Node\n    {\n        public int Hp { get; set; }\n"
        "        public override void _Ready()\n        {\n            Run(1);\n        }\n"
        "        private static async Task<int> Load(string path) => 1;\n    }\n}\n",
        ["namespace Game", "public sealed class Player : Node", "public override void _Ready()",
         "private static async Task<int> Load(string path) => 1;"],
    ),
    "gdscript": (
        "class_name Player\nextends Node\nsignal died(reason)\nenum State { IDLE, RUN }\n\n"
        "func _ready() -> void:\n\tpass\n\nstatic func make(a):\n\treturn a\n",
        ["class_name Player", "signal died(reason)", "enum State { IDLE, RUN }", "func _ready() -> void",
         "static func make(a)"],
    ),
    "rust": (
        "pub struct Point<'a> {\n    x: &'a str,\n}\nimpl<'a> Point<'a> {\n    pub fn new(x: &'a str) -> Self {\n"
        "        let c = '{';\n        Point { x }\n    }\n}\npub(crate) async fn run() {}\ntrait Shape {\n"
        "    fn area(&self) -> f64;\n}\nmacro_rules! hey { () => {} }\n",
        ["pub struct Point<'a>", "impl<'a> Point<'a>", "pub fn new(x: &'a str) -> Self", "pub(crate) async fn run()",
         "trait Shape", "fn area(&self) -> f64;", "macro_rules! hey { () => {} }"],
    ),
    "go": (
        "package main\n\ntype Server struct {\n\tport int\n}\n\nfunc (s *Server) Run(ctx context.Context) error {\n"
        "\treturn nil\n}\n\nfunc main() {\n}\n",
        ["type Server struct", "func (s *Server) Run(ctx context.Context) error", "func main()"],
    ),
    "cpp": (
        "#include <vector>\n/* class Nope { */\nnamespace app {\nclass Engine;\nclass Widget : public Base {\npublic:\n"
        "    int size() const {\n        return count(1);\n    }\n};\n}\n\nstd::vector<int> app::make(int n) {\n"
        "    for (int i = 0; i < n; ++i) {\n    }\n}\nint main() {\n}\n",
        ["namespace app", "class Widget : public Base", "int size() const", "std::vector<int> app::make(int n)",
         "int main()"],
    ),
}  # fmt: skip


@pytest.mark.parametrize("language", SOURCES)
def test_built_in_parser(language):
    source, expected = SOURCES[language]
    symbols = regex_outline(source, language)
    assert [s.text for s in symbols] == expected
    lines = source.split("\n")
    for symbol in symbols:
        assert symbol.text.split("(")[0].split("{")[0].strip() in lines[symbol.line - 1]


def test_nesting_depth():
    assert [s.depth for s in regex_outline(SOURCES["python"][0], "python")] == [0, 1, 1, 0]


def test_works_without_tree_sitter(monkeypatch, project):
    monkeypatch.setattr(ast_tools, "_load_parser", lambda language: None)
    root = project({"a.py": SOURCES["python"][0]})
    assert ast_map(root / "a.py", root).splitlines()[1] == "    5: class A(Base)"


def test_folder_map(project):
    root = project({
        "src/a.py": "def a(): pass\n", "src/b.go": "func B() {}\n", "node_modules/x.js": "function x() {}\n",
        ".hidden/y.py": "def y(): pass\n", "notes.txt": "def z(): pass\n", "crlf.py": "class C:\r\n    pass\r\n",
    })  # fmt: skip
    out = ast_map(root, root)
    assert "src/a.py\n    1: def a()" in out and "src/b.go\n    1: func B()" in out
    assert "    1: class C\n" in out
    assert not any(name in out for name in ("node_modules", ".hidden", "notes"))


def test_map_limits_and_errors(project):
    root = project({"big.py": "def f(): pass\n" * 300, "z.py": "", "a.txt": ""})
    out = ast_map(root, root, 20)
    assert len(out.splitlines()) == 20 and "truncated (1 more files)" in out
    assert ast_map(root / "nope.py", root).startswith("error: not found")
    assert ast_map(root / "a.txt", root).startswith("error: unsupported")


def anchor(root, name, number):
    line = (root / name).read_bytes().decode("utf-8").split("\n")[number - 1].rstrip("\r")
    return f"{number}:{line_hash(line)}"


def test_read_window(project):
    root = project({"a.py": "one\n\nthree\n"})
    assert read_window(root, "a.py") == (
        f"a.py lines 1-3 of 3\n1:{line_hash('one')}| one\n2:{line_hash('')}| \n3:{line_hash('three')}| three"
    )
    assert read_window(root, "a.py", 3, 99).endswith("| three")
    assert read_window(root, "a.py", 50) == "a.py has 3 lines"
    with pytest.raises(HashlineError, match="not found"):
        read_window(root, "nope.py")


def test_several_edits_use_the_original_line_numbers(project):
    root = project({"a.txt": "1\n2\n3\n4\n5\n"})
    edits = [
        {"op": "insert_after", "at": anchor(root, "a.txt", 5), "text": "6"},
        {"at": anchor(root, "a.txt", 2), "to": anchor(root, "a.txt", 3), "text": "two\nand\nthree"},
        {"op": "insert_after", "at": "0", "text": "0"},
        {"op": "delete", "at": anchor(root, "a.txt", 4)},
    ]
    result = apply_edits(root, "a.txt", edits)
    assert (root / "a.txt").read_bytes() == b"0\n1\ntwo\nand\nthree\n5\n6\n"
    assert "(4 changes)" in result and f"3:{line_hash('two')}| two" in result


def test_anchor_copied_with_code_works(project):
    root = project({"a.py": "x = 1\n"})
    apply_edits(root, "a.py", [{"at": f"{anchor(root, 'a.py', 1)}| x = 1", "text": "x = 2"}])
    assert (root / "a.py").read_text() == "x = 2\n"


def test_mismatch_changes_nothing_and_shows_fresh_anchors(project):
    root = project({"a.txt": "1\n2\n3\n"})
    edits = [{"at": anchor(root, "a.txt", 1), "text": "one"}, {"at": "3:000", "text": "three"}]
    assert line_hash("3") != "000"
    with pytest.raises(HashlineError, match="hash mismatch at line 3; nothing was changed") as caught:
        apply_edits(root, "a.txt", edits)
    assert anchor(root, "a.txt", 3) in str(caught.value)
    assert (root / "a.txt").read_bytes() == b"1\n2\n3\n"
    assert not (root / ".localforge").exists()


@pytest.mark.parametrize(
    "edits",
    [
        None, [], "x", [{}], [{"at": "1"}], [{"at": "1:zzz", "text": "x"}],
        [{"at": "A1", "op": "move"}], [{"at": "A1", "extra": 1, "text": "x"}], [{"at": "A1"}],
        [{"at": "99:abc", "text": "x"}], [{"at": "A3", "to": "A1", "text": "x"}],
        [{"at": "A1", "to": "A3", "text": "x"}, {"at": "A2", "text": "y"}],
    ],
)  # fmt: skip
def test_invalid_edits_are_refused(project, edits):
    root = project({"a.txt": "1\n2\n3\n"})
    if isinstance(edits, list):
        fill = {f"A{n}": anchor(root, "a.txt", n) for n in (1, 2, 3)}
        edits = [{k: fill.get(v, v) for k, v in e.items()} for e in edits]

    with pytest.raises(HashlineError):
        apply_edits(root, "a.txt", edits)
    assert (root / "a.txt").read_bytes() == b"1\n2\n3\n"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("a\r\nb\r\n", "a\r\nX\r\nY\r\n"),
        ("a\nb", "a\nX\nY"),
        ("\ufeffa\nb\n", "\ufeffa\nX\nY\n"),
        ("caf\u00e9\nb\n", "caf\u00e9\nX\nY\n"),
    ],
    ids=["crlf", "no final newline", "bom", "unicode"],
)
def test_file_format_is_preserved(project, before, after):
    root = project({"a.txt": before})
    apply_edits(root, "a.txt", [{"at": f"2:{line_hash('b')}", "text": "X\nY"}])
    assert (root / "a.txt").read_bytes().decode("utf-8") == after


def test_undo_walks_back_and_removes_created_files(project):
    root = project({"a.txt": "1\n"})
    apply_edits(root, "a.txt", [{"at": anchor(root, "a.txt", 1), "text": "2"}])
    apply_edits(root, "a.txt", [{"at": anchor(root, "a.txt", 1), "text": "3"}])
    apply_edits(root, "new/b.txt", [{"op": "insert_after", "at": "0", "text": "hello"}])
    assert (root / "new/b.txt").read_bytes() == b"hello\n"
    assert undo_last(root).startswith("removed new/b.txt")
    assert not (root / "new/b.txt").exists()
    undo_last(root)
    assert (root / "a.txt").read_bytes() == b"2\n"
    undo_last(root)
    assert (root / "a.txt").read_bytes() == b"1\n"
    with pytest.raises(HashlineError, match="nothing to undo"):
        undo_last(root)
    assert (root / ".localforge" / ".gitignore").read_text() == "*\n"


def test_undo_protects_later_changes(project, capsys):
    root = project({"a.txt": "1\n"})
    apply_edits(root, "a.txt", [{"at": anchor(root, "a.txt", 1), "text": "2"}])
    (root / "a.txt").write_bytes(b"my own work\n")
    assert cli.main(["undo", "--root", str(root)]) == 1
    assert (root / "a.txt").read_bytes() == b"my own work\n"
    assert cli.main(["undo", "--root", str(root), "--force"]) == 0
    assert (root / "a.txt").read_bytes() == b"1\n"


def test_paths_stay_inside_the_project(project, tmp_path):
    root = project({"a.txt": "1\n"})
    (tmp_path / "secret.txt").write_text("s")
    for path in ("../secret.txt", str(tmp_path / "secret.txt"), "a/../../secret.txt"):
        with pytest.raises(HashlineError, match="outside the project"):
            read_window(root, path)
        with pytest.raises(HashlineError, match="outside the project"):
            apply_edits(root, path, [{"op": "insert_after", "at": "0", "text": "x"}])


def test_binary_files_are_refused(project):
    root = project({})
    (root / "a.bin").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(HashlineError, match="not a UTF-8"):
        read_window(root, "a.bin")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_executable_bit_survives(project):
    root = project({"run.sh": "a\n"})
    (root / "run.sh").chmod(0o755)
    apply_edits(root, "run.sh", [{"at": anchor(root, "run.sh", 1), "text": "b"}])
    assert (root / "run.sh").stat().st_mode & 0o777 == 0o755
