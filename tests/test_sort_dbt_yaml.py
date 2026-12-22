"""scripts/sort_dbt_yaml.py: dbt YAML sorted by name at every level, comments kept with their item.

The expected files are written by hand from the rules in the script's docstring.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "sort_dbt_yaml.py"
spec = importlib.util.spec_from_file_location("sort_dbt_yaml", SCRIPT)
sort_dbt_yaml = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sort_dbt_yaml)

UNSORTED = """\
version: 2

# What this file holds.

metrics:
  - name: net
    label: Net  # the formula
    type: derived
    type_params:
      expr: gross - refunds
      metrics:
        - name: refunds
        - name: gross
    config:
      meta:
        synonyms: ["net", "after refunds"]

  # Refunds are positive.
  - name: refunds
    type: simple

  - name: gross
    type: simple

semantic_models:
  - name: daily
    entities:
      - name: revenue
        type: primary
    dimensions:
      - name: region
        type: categorical
      - name: event_date
        type: time
    measures:
      - name: refunds_eur
        agg: sum
      - name: gross_eur
        agg: sum

models:
  - name: core_b
    columns:
      # z is the last letter
      - name: z
        data_tests:
          - unique
          - not_null
      - name: a
        data_tests:
          - accepted_values:
              arguments:
                values: [EUR, USD, INR]
      - name: m  # middle
  - name: core_a
    description: >
      A folded description that
      spans two lines.
"""

# - metrics: gross, net, refunds. A derived metric's inputs: gross, refunds. The blank lines
#   between metrics stay between metrics; "# Refunds are positive." moves with refunds.
# - sections: version, models, semantic_models, metrics; "# What this file holds." stays.
# - columns: a, m, z; "# z is the last letter" moves with z, "# middle" stays on m's line.
# - data_tests (unique, not_null) and the values list keep their order; so do the keys.
SORTED = """\
version: 2

# What this file holds.

models:
  - name: core_a
    description: >
      A folded description that
      spans two lines.
  - name: core_b
    columns:
      - name: a
        data_tests:
          - accepted_values:
              arguments:
                values: [EUR, USD, INR]
      - name: m  # middle
      # z is the last letter
      - name: z
        data_tests:
          - unique
          - not_null

semantic_models:
  - name: daily
    entities:
      - name: revenue
        type: primary
    dimensions:
      - name: event_date
        type: time
      - name: region
        type: categorical
    measures:
      - name: gross_eur
        agg: sum
      - name: refunds_eur
        agg: sum

metrics:
  - name: gross
    type: simple

  - name: net
    label: Net  # the formula
    type: derived
    type_params:
      expr: gross - refunds
      metrics:
        - name: gross
        - name: refunds
    config:
      meta:
        synonyms: ["net", "after refunds"]

  # Refunds are positive.
  - name: refunds
    type: simple
"""


def test_sorts_every_named_list_and_keeps_comments():
    assert sort_dbt_yaml.sorted_text(UNSORTED) == SORTED


def test_sorted_text_is_unchanged():
    assert sort_dbt_yaml.sorted_text(SORTED) == SORTED


def test_comment_above_the_first_item_moves_with_it():
    text = """\
columns:
  # about b
  - name: b
  - name: a
"""
    assert (
        sort_dbt_yaml.sorted_text(text)
        == """\
columns:
  - name: a
  # about b
  - name: b
"""
    )


def test_comment_below_a_key_with_an_inline_comment_moves_with_the_first_item():
    # ruamel keeps "# about b" in the same token as "# the columns" (see take_before_first).
    text = """\
columns:  # the columns
  # about b
  - name: b
  - name: a
"""
    assert (
        sort_dbt_yaml.sorted_text(text)
        == """\
columns:  # the columns
  - name: a
  # about b
  - name: b
"""
    )


def test_comment_after_a_flow_list_moves_with_the_next_item():
    # The lines after `s: [1]` are kept on the list or after it, not on a key (see the script).
    text = """\
version: 2
metrics:
  - name: b
    s: [1]
  # about a
  - name: a
    s: [2]
# about models
models:
  - name: m
"""
    assert (
        sort_dbt_yaml.sorted_text(text)
        == """\
version: 2
# about models
models:
  - name: m
metrics:
  # about a
  - name: a
    s: [2]
  - name: b
    s: [1]
"""
    )


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_groups_are_sorted_and_come_before_models():
    text = """\
version: 2
models:
  - name: m
groups:
  - name: sales
    owner:
      name: Sales
  - name: finance
    owner:
      name: Finance
"""
    assert (
        sort_dbt_yaml.sorted_text(text)
        == """\
version: 2
groups:
  - name: finance
    owner:
      name: Finance
  - name: sales
    owner:
      name: Sales
models:
  - name: m
"""
    )


def test_check_fails_on_an_unsorted_file_and_changes_nothing(tmp_path):
    path = tmp_path / "_unsorted.yml"
    path.write_text(UNSORTED)
    result = run("--check", str(path))
    assert result.returncode == 1
    assert f"Not sorted: {path}" in result.stdout
    assert path.read_text() == UNSORTED


def test_sorts_the_file_then_check_passes(tmp_path):
    path = tmp_path / "_unsorted.yml"
    path.write_text(UNSORTED)
    assert run(str(path)).returncode == 0
    assert path.read_text() == SORTED
    assert run("--check", str(path)).returncode == 0
