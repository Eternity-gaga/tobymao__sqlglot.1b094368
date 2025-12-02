import typing as t

from sqlglot import expressions as exp


def replace_id_value(node, replacement_mapping: t.Dict[exp.Identifier, exp.Identifier]):
    return node
