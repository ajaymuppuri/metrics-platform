"""Sort the dbt YAML files under dbt/models/ by name, so every list reads A to Z.

    uv run python scripts/sort_dbt_yaml.py           # rewrite the files that aren't sorted
    uv run python scripts/sort_dbt_yaml.py --check   # list them and exit 1, change nothing
    uv run python scripts/sort_dbt_yaml.py FILE ...  # only these files

Rules:
- Every list whose items all have a `name` is sorted by name, at every level: groups, models,
  sources and their tables, columns, semantic models, entities, dimensions, measures,
  metrics, and a derived metric's input metrics.
- Top-level sections come in a fixed order: version, groups, sources, models,
  semantic_models, metrics; any other section follows in its written order.
- Lists without names keep their written order: data_tests, and lists of values such as
  synonyms or accepted values. So do the keys inside each item (`name` stays first).
- The files are written back with ruamel's layout (2-space indent, `- ` lists indented under
  their key), so --check also fails on a file indented another way.
- A comment on the line(s) above an item moves with that item. Blank lines between items
  stay where they are, so the spacing of a list doesn't change.

`make format` runs this script and `make lint` runs it with --check.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import CommentMark, YAMLError
from ruamel.yaml.tokens import CommentToken

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "dbt" / "models"
TOP_LEVEL_ORDER = ["version", "groups", "sources", "models", "semantic_models", "metrics"]
UNSORTED_KEYS = {"data_tests", "tests"}


def yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096  # never re-wrap a long line
    y.indent(mapping=2, sequence=4, offset=2)
    return y


# --- Comments -------------------------------------------------------------------------------
# ruamel keeps the blank and comment lines between two items in one of two places:
# - at the end of the item before: on the last key of its deepest last block mapping or list,
#   as the text after that value (the rest of the value's own line, then the lines below it);
# - after an item that ends in a flow list like `[a, b]`: on the list, as the lines before the
#   next item (seq.ca.items[i][1]), or after the collection that ends there (ca.end).
# Lines above the first item sit on the list (seq.ca.comment) and on the key that holds it.
# The sort takes all of them out, then writes each item's lines back as lines before it.


def is_block(node) -> bool:
    """A non-empty mapping or list written over several lines (not `[a, b]` or `{a: 1}`)."""
    return (
        isinstance(node, (CommentedMap, CommentedSeq))
        and len(node) > 0
        and not node.fa.flow_style()
    )


def end_slot(node):
    """The (comment dict, key, index) that holds the text after a block node's last line."""
    if not is_block(node):
        return None
    while True:
        if isinstance(node, CommentedMap):
            key, idx = list(node.keys())[-1], 2
        else:
            key, idx = len(node) - 1, 0
        if not is_block(node[key]):
            return node.ca.items, key, idx
        node = node[key]


def take_after(node) -> tuple[tuple[str, CommentMark] | None, str]:
    """Remove the text after a node's last line.

    Returns that line's own ending (an inline comment, kept with its column) and the lines below.
    """
    slot = end_slot(node)
    if slot is None:
        return None, ""
    ends = take_ends(node)
    items, key, idx = slot
    entry = items.get(key)
    if not entry or entry[idx] is None:
        return None, ends
    token = entry[idx]
    first, _, below = token.value.partition("\n")
    entry[idx] = None
    if not any(entry):
        del items[key]
    return (first + "\n", token.start_mark), below + ends


def take_ends(node) -> str:
    """Remove and return the lines kept after the end of a node or its last descendants.

    ruamel puts them there (ca.end) when the node's last line is a flow list or mapping.
    """
    text = ""
    while is_block(node):
        if node.ca.end:
            text = tokens_text(node.ca.end) + text
            node.ca.end = []
        node = node[list(node.keys())[-1]] if isinstance(node, CommentedMap) else node[-1]
    return text


def put_after(node, own: tuple[str, CommentMark] | None, below: str = "") -> None:
    """Write the text after a node's last line: its own ending, then the lines below it."""
    slot = end_slot(node)
    if slot is None or (own is None and not below):
        return
    text, mark = own or ("\n", CommentMark(0))
    items, key, idx = slot
    items.setdefault(key, [None, None, None, None])[idx] = CommentToken(text + below, mark, None)


def tokens_text(tokens) -> str:
    return "".join(" " * t.start_mark.column + t.value for t in tokens or [])


def text_tokens(text: str) -> list[CommentToken]:
    tokens = []
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" ")
        tokens.append(CommentToken(stripped, CommentMark(len(line) - len(stripped)), None))
    return tokens


def split_blanks(text: str) -> tuple[str, str]:
    """Split the lines between two items into the leading blank lines and the rest."""
    lines = text.splitlines(keepends=True)
    blanks = ""
    while lines and not lines[0].strip():
        blanks += lines.pop(0)
    return blanks, "".join(lines)


def take_before_first(seq: CommentedSeq, parent: CommentedMap | None, key) -> str:
    """Remove and return the lines above a list's first item.

    When the key that holds the list has an inline comment (`columns:  # ...`), ruamel keeps
    those lines after it, in the same token: the inline comment stays, the lines below it go.
    """
    above = ""
    if parent is not None and key in parent.ca.items:
        entry = parent.ca.items[key]
        token = entry[2] if len(entry) > 2 else None
        if token is not None and "\n" in token.value.rstrip("\n"):
            first, _, above = token.value.partition("\n")
            short = CommentToken(first + "\n", token.start_mark, None)
            entry[2] = short
            if seq.ca.comment and seq.ca.comment[0] is token:
                seq.ca.comment[0] = short
    tokens = None
    if seq.ca.comment and len(seq.ca.comment) > 1 and seq.ca.comment[1]:
        tokens = seq.ca.comment[1]
        seq.ca.comment[1] = None
    if parent is not None and key in parent.ca.items:
        entry = parent.ca.items[key]
        if len(entry) > 3 and entry[3]:
            tokens = tokens or entry[3]
            entry[3] = None
        if not any(entry):
            del parent.ca.items[key]
    return above + tokens_text(tokens)


def put_before_first(seq: CommentedSeq, parent: CommentedMap | None, key, text: str) -> None:
    if not text:
        return
    tokens = text_tokens(text)
    seq.ca.comment = [None, tokens]
    if parent is not None:
        parent.ca.items.setdefault(key, [None, None, None, None])[3] = tokens


# --- Sorting --------------------------------------------------------------------------------


def is_named_list(node) -> bool:
    return (
        isinstance(node, CommentedSeq)
        and len(node) > 1
        and all(isinstance(i, CommentedMap) and isinstance(i.get("name"), str) for i in node)
    )


def sort_seq(seq: CommentedSeq, parent: CommentedMap | None, key) -> None:
    """Sort a list of named items; the comment lines above an item move with it."""
    n = len(seq)
    order = sorted(range(n), key=lambda i: seq[i]["name"])
    if order == list(range(n)):
        return
    # between[i]: the lines between item i-1 and item i (between[0]: above the first item).
    between = [take_before_first(seq, parent, key)] + [""] * n
    own = []
    for i in range(n):
        o, below = take_after(seq[i])
        own.append(o)
        between[i + 1] += below
        entry = seq.ca.items.pop(i + 1, None) if i + 1 < n else None
        if entry:
            between[i + 1] += tokens_text(entry[1])
    # Blank lines stay where they are; comment lines go with the item below them.
    blanks, above = zip(*(split_blanks(t) for t in between[:n]), strict=True)
    tail = between[n]  # after the last item: stays at the end of the list
    seq[:] = [seq[i] for i in order]
    put_before_first(seq, parent, key, blanks[0] + above[order[0]])
    for pos, old in enumerate(order):
        if pos > 0 and blanks[pos] + above[old]:
            seq.ca.items[pos] = [None, text_tokens(blanks[pos] + above[old]), None, None]
        put_after(seq[pos], own[old], tail if pos == n - 1 else "")


def sort_node(node, parent: CommentedMap | None = None, key=None) -> None:
    if isinstance(node, CommentedMap):
        for k, v in node.items():
            if k not in UNSORTED_KEYS:
                sort_node(v, node, k)
    elif isinstance(node, CommentedSeq):
        for item in node:
            sort_node(item)
        if is_named_list(node):
            sort_seq(node, parent, key)


def order_top_level(doc: CommentedMap) -> None:
    """Put the top-level sections in TOP_LEVEL_ORDER; comment lines move with their section."""
    keys = list(doc.keys())
    rank = {k: i for i, k in enumerate(TOP_LEVEL_ORDER)}
    wanted = sorted(keys, key=lambda k: (rank.get(k, len(rank)), keys.index(k)))
    if wanted == keys:
        return
    if wanted[0] != keys[0] or not all(is_block(doc[k]) for k in keys[1:]):
        raise ValueError(
            "put `version: 2` first and the sections after it in this order: "
            + ", ".join(TOP_LEVEL_ORDER[1:])
        )
    # The lines after `version: 2` stay there; those after a section move with the next one.
    own, between = {}, [""] * (len(keys) + 1)
    for i, k in enumerate(keys[1:], start=1):
        own[k], between[i + 1] = take_after(doc[k])
    blanks, above = {}, {keys[1]: ""}
    for i, k in enumerate(keys[2:], start=2):
        blanks[i], above[k] = split_blanks(between[i])
    tail = between[len(keys)]
    values = {k: doc.pop(k) for k in keys}
    for k in wanted:
        doc[k] = values[k]
    if above[wanted[1]]:  # lines above the new first section go after `version: 2`
        entry = doc.ca.items.setdefault(keys[0], [None, None, None, None])
        text = entry[2].value if entry[2] else "\n"
        entry[2] = CommentToken(text + above[wanted[1]], CommentMark(0), None)
    for pos, k in enumerate(wanted[1:], start=1):
        below = tail if pos == len(wanted) - 1 else blanks[pos + 1] + above[wanted[pos + 1]]
        put_after(doc[k], own[k], below)


def sorted_text(text: str) -> str:
    y = yaml()
    doc = y.load(text)
    if isinstance(doc, CommentedMap):
        sort_node(doc)
        order_top_level(doc)
    out = io.StringIO()
    y.dump(doc, out)
    return out.getvalue()


def main(argv: list[str]) -> int:
    check = "--check" in argv
    paths = [Path(a) for a in argv if a != "--check"] or sorted(MODELS.rglob("*.yml"))
    changed, failed = [], False
    for path in paths:
        text = path.read_text()
        try:
            new = sorted_text(text)
        except (YAMLError, ValueError) as e:  # bad YAML, or a section order it won't change
            print(f"{path}: {e}")
            failed = True
            continue
        if new != text:
            changed.append(path)
            if not check:
                path.write_text(new)
    for path in changed:
        print(f"{'Not sorted' if check else 'Sorted'}: {path}")
    if check and changed:
        print("Run `make format` to sort them (it also fixes their indentation).")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
