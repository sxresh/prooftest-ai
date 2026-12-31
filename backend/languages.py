"""Parse a single source buffer in the bounded analysis worker. Never invoke compilers."""

from importlib import import_module

GRAMMARS = {
    "java": ("java", "language"),
    "c": ("c", "language"),
    "h": ("c", "language"),
    "cpp": ("cpp", "language"),
    "cc": ("cpp", "language"),
    "cxx": ("cpp", "language"),
    "hpp": ("cpp", "language"),
    "js": ("javascript", "language"),
    "jsx": ("javascript", "language"),
    "mjs": ("javascript", "language"),
    "ts": ("typescript", "language_typescript"),
    "tsx": ("typescript", "language_tsx"),
    "go": ("go", "language"),
}
SUFFIXES = (".py", *(f".{ext}" for ext in GRAMMARS))


def inspect_source(source: str, filename: str, limit: int):
    from tree_sitter import Language, Parser

    from backend.analysis_engine import Finding

    grammar, method = GRAMMARS[filename.rsplit(".", 1)[1]]
    parser = Parser(Language(getattr(import_module("tree_sitter_" + grammar), method)()))
    data = source.encode()
    tree = parser.parse(data)
    cursor = tree.walk()
    findings = []
    lines = data.split(b"\n")

    def add(node, rule, title, explanation, severity="error"):
        row, offset = node.start_point
        col = len(lines[row][:offset].decode("utf8", "replace")) + 1
        findings.append(
            Finding(
                rule,
                title,
                explanation,
                severity,
                row + 1,
                col,
                f"{filename}:{row + 1}:{col}",
                "analysis_engine",
            )
        )

    while len(findings) <= limit:
        node = cursor.node
        if node.is_missing:
            token = node.type
            if token in (";", ")", "}", "]", ",", ":"):
                add(
                    node,
                    "TS-MISSING",
                    "Missing " + token,
                    f"Insert {token} here to complete the statement or expression.",
                )
            else:
                add(
                    node,
                    "TS-SYNTAX",
                    "Incomplete expression",
                    "A required part of this expression is missing. Check the values and surrounding delimiters.",
                )
        elif node.is_error:
            add(
                node,
                "TS-SYNTAX",
                "Unexpected syntax",
                "The parser could not interpret this section. Check for a missing value, separator or closing bracket.",
            )
        elif node.type in ("==", "!=") and grammar in ("javascript", "typescript"):
            add(
                node,
                "JS-EQUALITY",
                "Loose comparison",
                "This comparison may convert values before comparing them. Use strict equality if their types must match.",
                "warning",
            )
        elif (
            node.type in ("identifier", "field_identifier")
            and grammar in ("c", "cpp")
            and node.parent.type == "call_expression"
            and node.text in (b"strcpy", b"gets", b"sprintf")
        ):
            add(
                node,
                "C-BOUNDS",
                "Unbounded buffer operation",
                "Check the destination capacity and use a size-aware operation.",
                "warning",
            )
        elif (
            node.type == "catch_clause"
            and node.child_by_field_name("body") is not None
            and not node.child_by_field_name("body").named_child_count
        ):
            add(
                node,
                "EMPTY-CATCH",
                "Error silently ignored",
                "An empty catch hides failures. Handle the exception or propagate it.",
                "warning",
            )
        elif (
            node.type in ("binary_expression", "binary_operator")
            and node.child_by_field_name("operator") is not None
            and node.child_by_field_name("operator").type in ("/", "%")
            and node.child_by_field_name("right") is not None
            and node.child_by_field_name("right").text == b"0"
        ):
            add(
                node,
                "ZERO-DIVISOR",
                "Literal zero divisor",
                "Division or remainder by zero can fail or produce a non-finite value. Check the denominator first.",
            )
        if not node.is_error and cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return findings
    return findings
